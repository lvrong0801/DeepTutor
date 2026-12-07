# -*- coding: utf-8 -*-
"""独立异步流式执行器；标准库运行，禁止把估算Token或缓存命中冒充实测。"""
from __future__ import annotations

import concurrent.futures
import copy
import hashlib
import http.client
import json
import math
import os
import random
import socket
import sqlite3
import statistics
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from functools import lru_cache
from datetime import datetime, timezone

from config import CACHE_VARIANTS, MIN_SUCCESS_PCT, REQUESTS_PER_CONCURRENCY

for _key in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(_key, None)
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"

_Encoding = None
WARMUP_INDEX_BASE = 1000000


class _OfflineEncoding:
    """仅--allow-offline用于构造回环Mock语料，绝不代表模型真实分词。"""
    @staticmethod
    def encode(text):
        return list(text)


def _encoding():
    global _Encoding
    if _Encoding is None:
        try:
            import tiktoken
            _Encoding = tiktoken.get_encoding("cl100k_base")
        except ImportError:
            raise RuntimeError("压测机需要安装 tiktoken，用于构造初始语料；最终长度以真实usage校准")
    return _Encoding




def token_count(text: str) -> int:
    encoder = _encoding()
    return len(encoder.encode(text))


def _exact_text(text: str, target: int) -> str:
    """裁到估算 Token 目标；最终以服务端 usage 校准，不声称估算就是模型分词。"""
    if target <= 0:
        return ""
    # 连续重复片段的累计长度近似为线性，先用下界减少长文本二分调用。
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if token_count(text[:mid]) <= target:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


@lru_cache(maxsize=80)
def _body(tokens: int, seed: int, topics) -> str:
    """按已知片段长度累加，最后只裁剪一次，避免长输入反复全量分词。"""
    if tokens <= 0:
        return ""
    encoder = _encoding()
    pool = [(item, len(encoder.encode(item))) for item in topics]
    if not pool or any(not text or size <= 0 for text, size in pool):
        raise ValueError("语料片段必须为非空且能生成Token")
    rng = random.Random(seed)
    pieces, total = [], 0
    order = list(pool)
    while total < tokens:
        rng.shuffle(order)
        for text, size in order:
            pieces.append(text)
            total += size
            if total >= tokens:
                break
    return _exact_text("".join(pieces), tokens)


def build_messages(scenario: dict, index: int, topics, tail: str,
                    prefix_ratio: float = .90, input_scale: float = 1.0) -> list:
    """普通请求用相同语料的不同排列；缓存请求固定前90%，仅尾部变化。"""
    topics = tuple(topics)
    target = int(scenario["input_tokens"] * input_scale)
    if scenario["prefix_cache_target_pct"]:
        prefix_tokens = int(target * prefix_ratio)
        prefix = _body(prefix_tokens, 20261123, topics)
        suffix_tokens = target - prefix_tokens
        suffix = f"请求序号{index % CACHE_VARIANTS}，请分析下列补充约束："
        suffix += _body(suffix_tokens - token_count(suffix) - token_count(tail),
                        20270000 + scenario["number"] * 100 + index % CACHE_VARIANTS, topics)
        text = prefix + suffix + tail
    else:
        head = f"性能样本{index}，请完整阅读以下材料："
        body_tokens = target - token_count(head) - token_count(tail)
        reference = _body(body_tokens, 20261123 + scenario["number"], topics)
        parts = [part for part in reference.replace("；", "；|").replace("。", "。|").split("|") if part]
        if len(parts) < 4:
            width = max(1, len(reference) // 16)
            parts = [reference[pos:pos + width] for pos in range(0, len(reference), width)]
        random.Random(20261123 + index * 7919).shuffle(parts)
        body = "".join(parts)
        if len(body) < len(reference):
            body += reference[len(body):]
        elif len(body) > len(reference):
            body = body[:len(reference)]
        text = head + body + tail
    return [{"role": "user", "content": text}]


def percentile(values, p):
    data = sorted(v for v in values if v is not None and math.isfinite(v))
    if not data:
        return None
    return data[max(0, math.ceil(len(data) * p) - 1)]


def mean(values):
    data = [v for v in values if v is not None and math.isfinite(v)]
    return statistics.mean(data) if data else None


def cached_from_usage(usage: dict):
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    if cached is None:
        cached = usage.get("cached_tokens")
    if cached is None:
        cached = usage.get("prompt_cache_hit_tokens")
    return cached


def empty_trace(index, key_index=0):
    return {
        "request_index": index, "key_index": key_index, "phase": "measurement",
        "start_ts": None, "end_ts": None, "wall_ms": None, "ttft_ms": None,
        "tpot_ms": None, "itl_ms": None, "prompt_tokens": None,
        "completion_tokens": None, "cached_tokens": None, "success": False,
        "error": None, "error_detail": None, "http_status": None,
        "finish_reason": None, "done_seen": False, "usage_complete": False,
        "cache_usage_observed": False, "response_chars": 0, "response_sha256": None,
    }


def request_parameters(url, api_key, model, messages, max_tokens):
    """返回经显式主机会议校验的请求配置；asyncio不使用易受代理影响的系统连接池。"""
    from urllib.parse import urlparse
    endpoint = urlparse(url)
    if endpoint.scheme not in ("http", "https") or not endpoint.hostname:
        raise ValueError("异步流式请求需要有效HTTP(S) URL")
    path = endpoint.path or "/"
    if endpoint.query:
        path += "?" + endpoint.query
    body = json.dumps({
        "model": model, "messages": messages, "max_tokens": max_tokens,
        "min_tokens": max_tokens, "ignore_eos": True, "temperature": 0.0,
        "stream": True, "stream_options": {"include_usage": True},
    }, ensure_ascii=False).encode("utf-8")
    return {
        "host": endpoint.hostname, "port": endpoint.port or (443 if endpoint.scheme == "https" else 80),
        "ssl": endpoint.scheme == "https", "path": path,
        "headers": {"Authorization": "Bearer " + api_key, "Content-Type": "application/json",
                    "Accept": "text/event-stream", "Connection": "close"},
        "body": body,
    }


def stream_chat(url, api_key, model, messages, max_tokens, timeout,
                index=0, key_index=0):
    """逐SSE事件采样，保留每个成功/失败请求的原始证据。"""
    import config as cfg
    if model != cfg.MODEL_ID:
        raise ValueError(f"模型ID必须逐字为 {cfg.MODEL_ID}")
    trace = empty_trace(index, key_index)
    start = time.perf_counter()
    trace["start_ts"] = time.time()
    body = json.dumps({
        "model": model, "messages": messages, "max_tokens": max_tokens,
        "min_tokens": max_tokens, "ignore_eos": True, "temperature": 0.0,
        "stream": True, "stream_options": {"include_usage": True},
    }, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={
        "Authorization": "Bearer " + api_key, "Content-Type": "application/json",
        "Accept": "text/event-stream",
    })
    chunks, events, usage = [], [], {}
    done = False

    def event(payload, received_at):
        nonlocal done
        if payload == b"[DONE]":
            done = True
            return
        data = json.loads(payload.decode("utf-8"))
        if data.get("error"):
            raise ValueError("流内错误: " + str(data["error"])[:800])
        if isinstance(data.get("usage"), dict):
            usage.update(data["usage"])
        for choice in data.get("choices") or []:
            delta = choice.get("delta") or {}
            text = delta.get("content")
            if text:
                now = received_at
                events.append(now)
                chunks.append(text)
                if trace["ttft_ms"] is None:
                    trace["ttft_ms"] = (now - start) * 1000
            if choice.get("finish_reason"):
                trace["finish_reason"] = choice["finish_reason"]

    try:
        with urllib.request.urlopen(request, timeout=float(timeout)) as response:
            trace["http_status"] = response.status
            buf = b""
            while not done:
                block = response.read1(65536)
                if not block:
                    break
                # 同一read1可能有多个SSE事件；以read1返回时刻近似本批字节到达，
                # 不将后续JSON解析耗时误算为TTFT；非逐Token到达时间戳。
                received_at = time.perf_counter()
                lines = (buf + block).split(b"\n")
                buf = lines.pop()
                for line in lines:
                    line = line.strip()
                    if line.startswith(b"data:"):
                        event(line[5:].strip(), received_at)
                    if done:
                        break
                if done:
                    break
            if not done and buf.strip().startswith(b"data:"):
                event(buf.strip()[5:].strip(), time.perf_counter())
            if not done:
                trace["error"] = "stream_ended_without_done"
        trace["wall_ms"] = (time.perf_counter() - start) * 1000
        trace["done_seen"] = done
        text = "".join(chunks)
        trace["response_chars"] = len(text)
        trace["response_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None
        trace["itl_ms"] = mean([(b - a) * 1000 for a, b in zip(events, events[1:])]) if len(events) > 1 else None
        cached = cached_from_usage(usage)
        trace["prompt_tokens"] = usage.get("prompt_tokens")
        trace["completion_tokens"] = usage.get("completion_tokens")
        trace["cached_tokens"] = cached
        trace["usage_complete"] = isinstance(trace["prompt_tokens"], int) and isinstance(trace["completion_tokens"], int)
        trace["cache_usage_observed"] = cached is not None
        if trace["usage_complete"] and trace["wall_ms"] is not None and trace["ttft_ms"] is not None:
            trace["tpot_ms"] = ((trace["wall_ms"] - trace["ttft_ms"]) /
                                 max(1, trace["completion_tokens"] - 1))
        if not text:
            # 仅1-token校准可用：流结束、finish和usage都必须完整；正式请求成功仍走原有TTFT校验。
            probe_only = (max_tokens == 1 and done and bool(trace["finish_reason"]) and
                          trace["completion_tokens"] == 1 and trace["usage_complete"])
            trace["success"] = probe_only
            trace["error"] = None if probe_only else "empty_content"
        elif not done or not trace["finish_reason"]:
            trace["error"] = "stream_integrity_error"
        elif trace["ttft_ms"] is None or not trace["usage_complete"]:
            trace["error"] = "missing_usage_or_ttft"
        else:
            trace["success"] = True
    except urllib.error.HTTPError as exc:
        trace["http_status"] = exc.code
        trace["error"] = "http_5xx" if exc.code >= 500 else (
            "http_429" if exc.code == 429 else "http_4xx")
        try:
            trace["error_detail"] = exc.read().decode("utf-8", "replace")[-1000:]
        except Exception:
            trace["error_detail"] = str(exc)
    except (TimeoutError, socket.timeout) as exc:
        trace["error"] = "timeout"
        trace["error_detail"] = str(exc)
    except (urllib.error.URLError, ConnectionError, OSError, http.client.HTTPException) as exc:
        trace["error"] = "network_error"
        trace["error_detail"] = str(exc)[:1000]
    except json.JSONDecodeError as exc:
        trace["error"] = "sse_parse_error"
        trace["error_detail"] = str(exc)
    except ValueError as exc:
        trace["error"] = "stream_error" if str(exc).startswith("流内错误") else "protocol_error"
        trace["error_detail"] = str(exc)[:1000]
    except Exception as exc:
        trace["error"] = "client_error"
        trace["error_detail"] = f"{type(exc).__name__}: {exc}"[:1000]
    if trace["wall_ms"] is None:
        trace["wall_ms"] = (time.perf_counter() - start) * 1000
    trace["end_ts"] = trace["start_ts"] + trace["wall_ms"] / 1000.0
    return trace


async def _async_stream_trace(parameters, model, max_tokens, timeout, index, key_index):
    """单请求异步SSE读取。每次块读取均采样单调时钟及以epoch秒表示的审计锚点。"""
    import asyncio
    import ssl
    trace = empty_trace(index, key_index)
    wall_start = time.perf_counter()
    trace["start_ts"] = time.time()
    chunks, events, usage, done = [], [], {}, False
    context = ssl.create_default_context() if parameters["ssl"] else None

    def event(payload, received_at):
        nonlocal done
        if payload == b"[DONE]":
            done = True
            return
        data = json.loads(payload.decode("utf-8"))
        if data.get("error"):
            raise ValueError("流内错误: " + str(data["error"])[:800])
        if isinstance(data.get("usage"), dict):
            usage.update(data["usage"])
        for choice in data.get("choices") or []:
            text = (choice.get("delta") or {}).get("content")
            if text:
                events.append(received_at)
                chunks.append(text)
                if trace["ttft_ms"] is None:
                    trace["ttft_ms"] = (received_at - wall_start) * 1000
            if choice.get("finish_reason"):
                trace["finish_reason"] = choice["finish_reason"]

    async def read_response():
        nonlocal done
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(
                parameters["host"], parameters["port"], ssl=context,
                happy_eyeballs_delay=0), timeout)
        except asyncio.TimeoutError:
            raise TimeoutError("连接超时")
        try:
            import urllib.parse
            host = urllib.parse.quote(parameters["host"])
            headers = {"Host": host if parameters["port"] in (80, 443)
                       else f"{host}:{parameters['port']}", "Content-Length": str(len(parameters["body"])),
                       **parameters["headers"]}
            writer.write(("POST " + parameters["path"] + " HTTP/1.1\r\n" +
                          "".join(f"{key}: {value}\r\n" for key, value in headers.items()) +
                          "\r\n").encode("utf-8") + parameters["body"])
            await asyncio.wait_for(writer.drain(), timeout)
            try:
                header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
            except asyncio.IncompleteReadError as exc:
                raise http.client.HTTPException("响应头未完整返回") from exc
            lines = header[:-4].split(b"\r\n")
            buffer = b""
            raw_status = lines[0]
            parts = raw_status.decode("latin-1").split(None, 2)
            if len(parts) < 2 or not parts[1].isdigit():
                raise http.client.HTTPException("HTTP响应状态无效")
            trace["http_status"] = int(parts[1])
            response_headers = {}
            for line in lines[1:]:
                name, sep, value = line.partition(b":")
                if sep:
                    response_headers[name.decode("latin-1").lower()] = value.strip().decode("latin-1")
            if not 200 <= trace["http_status"] < 300:
                # 读错误正文有明确边界，绝不将流结束符视为原始4xx/5xx而被吞掉。
                body = bytearray(buffer)
                if response_headers.get("transfer-encoding", "").lower() == "chunked":
                    # 网关通常标准错误直接JSON；错误流也交给分段解析，保持原始错误分类。
                    buffer = _decode_http_chunks(bytes(body))[0]
                    body = bytearray(buffer)
                else:
                    length = response_headers.get("content-length")
                    remainder = int(length) - len(body) if length and length.isdigit() else None
                    while remainder is None or remainder > 0:
                        block = await asyncio.wait_for(reader.read(min(65536, remainder or 65536)), timeout)
                        if not block:
                            break
                        body.extend(block)
                        if remainder is not None:
                            remainder -= len(block)
                trace["error"] = "http_5xx" if trace["http_status"] >= 500 else (
                    "http_429" if trace["http_status"] == 429 else "http_4xx")
                trace["error_detail"] = bytes(body).decode("utf-8", "replace")[-1000:]
                return

            def process_line(line, received_at):
                nonlocal done
                if line.strip().startswith(b"data:"):
                    event(line.strip()[5:].strip(), received_at)

            if response_headers.get("transfer-encoding", "").lower() == "chunked":
                decoded = b""
                chunk_end = False
                while not done and not chunk_end:
                    block = await asyncio.wait_for(reader.read(65536), timeout)
                    if not block:
                        break
                    received_at = time.perf_counter()
                    buffer += block
                    while True:
                        buffer, chunk, chunk_end = _decode_http_chunks(buffer)
                        if not chunk and not chunk_end:
                            break
                        decoded += chunk
                        lines = decoded.split(b"\n")
                        decoded = lines.pop()
                        for line in lines:
                            process_line(line, received_at)
                            if done:
                                break
                        if done or chunk_end:
                            break
                if not done:
                    buffer = decoded
            else:
                while not done:
                    block = await asyncio.wait_for(reader.read(65536), timeout)
                    if not block:
                        break
                    received_at = time.perf_counter()
                    lines = (buffer + block).split(b"\n")
                    buffer = lines.pop()
                    for line in lines:
                        process_line(line, received_at)
                        if done:
                            break
            if not done and buffer.strip().startswith(b"data:"):
                process_line(buffer, time.perf_counter())
            if not done:
                trace["error"] = "stream_ended_without_done"
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except (OSError, RuntimeError):
                pass

    try:
        await read_response()
        trace["done_seen"] = done
        text = "".join(chunks)
        trace["response_chars"] = len(text)
        trace["response_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None
        trace["itl_ms"] = mean([(b - a) * 1000 for a, b in zip(events, events[1:])]) if len(events) > 1 else None
        trace["prompt_tokens"] = usage.get("prompt_tokens")
        trace["completion_tokens"] = usage.get("completion_tokens")
        trace["cached_tokens"] = cached_from_usage(usage)
        trace["usage_complete"] = (isinstance(trace["prompt_tokens"], int) and
                                   isinstance(trace["completion_tokens"], int))
        trace["cache_usage_observed"] = trace["cached_tokens"] is not None
        if trace["usage_complete"] and trace["ttft_ms"] is not None:
            trace["tpot_ms"] = ((time.perf_counter() - wall_start) * 1000 -
                                trace["ttft_ms"]) / max(1, trace["completion_tokens"] - 1)
        if not text:
            probe_only = (max_tokens == 1 and done and bool(trace["finish_reason"]) and
                          trace["completion_tokens"] == 1 and trace["usage_complete"])
            trace["success"] = probe_only
            trace["error"] = None if probe_only else "empty_content"
        elif not done or not trace["finish_reason"]:
            trace["error"] = "stream_integrity_error"
        elif trace["ttft_ms"] is None or not trace["usage_complete"]:
            trace["error"] = "missing_usage_or_ttft"
        else:
            trace["success"] = True
    except (ConnectionError, http.client.HTTPException) as exc:
        trace["error"] = "network_error"
        trace["error_detail"] = str(exc)[:1000]
    except OSError as exc:
        # Windows连接拒绝也可能表现为含WSAETIMEDOUT的OSError，先保留Socket errno。
        if isinstance(exc, socket.timeout) or exc.errno in (10060, 110):
            trace["error"] = "timeout"
        else:
            trace["error"] = "network_error"
        trace["error_detail"] = str(exc)[:1000]
    except (asyncio.TimeoutError, TimeoutError) as exc:
        trace["error"] = "timeout"
        trace["error_detail"] = str(exc)
    except json.JSONDecodeError as exc:
        trace["error"] = "sse_parse_error"
        trace["error_detail"] = str(exc)
    except ValueError as exc:
        trace["error"] = "stream_error" if str(exc).startswith("流内错误") else "protocol_error"
        trace["error_detail"] = str(exc)[:1000]
    except Exception as exc:
        trace["error"] = "client_error"
        trace["error_detail"] = f"{type(exc).__name__}: {exc}"[:1000]
    if trace["http_status"] is not None and not 200 <= trace["http_status"] < 300:
        trace["error"] = ("http_5xx" if trace["http_status"] >= 500 else
                          "http_429" if trace["http_status"] == 429 else "http_4xx")
        trace["success"] = False
        trace["done_seen"] = False
        trace["usage_complete"] = False
        trace["cache_usage_observed"] = False
        trace["prompt_tokens"] = None
        trace["completion_tokens"] = None
        trace["cached_tokens"] = None
        trace["ttft_ms"] = None
        trace["tpot_ms"] = None
    trace["wall_ms"] = (time.perf_counter() - wall_start) * 1000
    trace["end_ts"] = time.time()
    return trace


def _decode_http_chunks(buffer):
    """返回剩余字节、本次完整chunk载荷、是否终止；不吞半个chunk。"""
    output = []
    while True:
        separator = buffer.find(b"\r\n")
        if separator < 0:
            return buffer, b"".join(output), False
        try:
            size = int(buffer[:separator].split(b";", 1)[0], 16)
        except ValueError as exc:
            raise ValueError("无效的HTTP chunk长度") from exc
        need = separator + 2 + size + 2
        if len(buffer) < need:
            return buffer, b"".join(output), False
        output.append(buffer[separator + 2:separator + 2 + size])
        buffer = buffer[need:]
        if size == 0:
            return buffer, b"".join(output), True


async def _async_tier(scenario, runtime, concurrency, messages, keys, worker_counts, audit_path):
    """每Key独立工作池+固定请求分片，逐条提交SQLite；失败绝不重试。"""
    import asyncio
    db = sqlite3.connect(audit_path)
    lock = asyncio.Lock()
    counters = {"completed": 0, "active": 0, "peak": 0}
    key_active = [0] * len(keys)
    key_peak = [0] * len(keys)
    simulation = runtime.get("_offline_simulation")

    async def worker(key_index, index):
        async with lock:
            key_active[key_index] += 1
            key_peak[key_index] = max(key_peak[key_index], key_active[key_index])
            counters["active"] += 1
            counters["peak"] = max(counters["peak"], counters["active"])
        started = time.time()
        try:
            if simulation:
                row = await simulation(messages[index], scenario, index, key_index, started)
                row["start_ts"] = started
                row["end_ts"] = time.time()
            elif runtime.get("_offline_request_wrapper"):
                request_fn = runtime["_offline_request_wrapper"]
                row = await asyncio.to_thread(request_fn, runtime["url"], keys[key_index],
                    scenario["model"], messages[index], scenario["output_tokens"],
                    scenario["read_timeout_s"], index, key_index)
                # 给纯内存的旧回归函数一个真实的非零在途窗口，不修改其业务响应。
                await asyncio.sleep(.002)
                row["start_ts"] = started
                row["end_ts"] = time.time()
            else:
                row = await _async_stream_trace(request_parameters(
                    runtime["url"], keys[key_index], scenario["model"], messages[index],
                    scenario["output_tokens"]), scenario["model"], scenario["output_tokens"],
                    scenario["read_timeout_s"], index, key_index)
            if row.get("phase") != "measurement" or row.get("key_index") != key_index:
                raise ValueError("执行器未取得正确的phase或Key索引")
            async with lock:
                write_audit(db, row)
                counters["completed"] += 1
        finally:
            async with lock:
                key_active[key_index] -= 1
                counters["active"] -= 1
        return row

    # 每槽连续处理4个请求；创建器先注册全部任务，统一await避免首个返回即提前结束档位。
    try:
        tasks = []
        for key_index, count in enumerate(worker_counts):
            indices = worker_indices(keys, concurrency, key_index)
            for slot in range(count):
                shard = indices[slot * 4:(slot + 1) * 4]
                async def consume(key_index=key_index, shard=shard):
                    for index in shard:
                        await worker(key_index, index)
                tasks.append(asyncio.create_task(consume()))
        await asyncio.gather(*tasks)
    finally:
        db.close()
    return counters["peak"], key_peak, counters["completed"]


def worker_indices(keys, concurrency, key_index):
    """均衡整数分片：C必须可被Key数整除；本函数仅在该前置下使用。"""
    shard = concurrency // len(keys) * 4
    return range(key_index * shard, (key_index + 1) * shard)


def _run_sync_shards(scenario, runtime, concurrency, messages, keys, worker_counts, audit_path, request_fn):
    """只用于很小规模的同步单测。时间锚点在请求开始已写入，补齐模拟请求完成时间。"""
    db = sqlite3.connect(audit_path, check_same_thread=False)
    write_lock = threading.Lock()
    active_lock = threading.Lock()
    active = [0] * len(keys)
    peaks = [0] * len(keys)
    total_active = [0, 0]
    completed = [0]

    def worker(key_index, indices):
        nonlocal db
        for index in indices:
            with active_lock:
                active[key_index] += 1
                peaks[key_index] = max(peaks[key_index], active[key_index])
                total_active[0] += 1
                total_active[1] = max(total_active[1], total_active[0])
            started = time.time()
            try:
                row = request_fn(runtime["url"], keys[key_index], scenario["model"], messages[index],
                                 scenario["output_tokens"], scenario["read_timeout_s"], index, key_index)
                row.setdefault("start_ts", started)
                if row.get("start_ts") is None:
                    row["start_ts"] = started
                if row.get("end_ts") is None:
                    row["end_ts"] = time.time()
                if row.get("phase") != "measurement" or row.get("key_index") != key_index:
                    raise ValueError("Mock未返回指定Key索引")
                with write_lock:
                    write_audit(db, row)
                    completed[0] += 1
            finally:
                with active_lock:
                    active[key_index] -= 1
                    total_active[0] -= 1

    def shard(key_index, worker_count):
        indices = worker_indices(keys, concurrency, key_index)
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(worker, key_index, indices[slot * 4:(slot + 1) * 4])
                       for slot in range(worker_count)]
            for future in futures:
                future.result()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(keys)) as pool:
            futures = [pool.submit(shard, i, count) for i, count in enumerate(worker_counts)]
            for future in futures:
                future.result()
    finally:
        if db is not None:
            db.close()
    return total_active[1], peaks, completed[0]


def contract_violations(scenario, result):
    """单档SLO判定；同一份汇总可按自身或被继承场景的合同复核。"""
    reasons = []
    ttft_limit = scenario["ttft_limit_ms"]
    if ttft_limit is not None:
        if result["ttft_avg_ms"] is None:
            reasons.append("无有效平均TTFT")
        elif not result["ttft_avg_ms"] < ttft_limit:
            reasons.append(f"平均TTFT未严格小于 {ttft_limit}ms")
    if result["tpot_avg_ms"] is None:
        reasons.append("无有效平均TPOT")
    elif not result["tpot_avg_ms"] < scenario["tpot_limit_ms"]:
        reasons.append(f"平均TPOT未严格小于 {scenario['tpot_limit_ms']}ms")
    if result["success_pct"] < scenario["success_min_pct"]:
        reasons.append(f"成功率低于{scenario['success_min_pct']}%")
    if not result["infrastructure_clean"]:
        reasons.append("存在5xx或连接/超时异常")
    if not result["output_contract_match"]:
        reasons.append("成功请求的服务端输出Token与场景固定输出不一致")
    if scenario.get("prefix_cache_target_pct"):
        if not result["usage_complete"] or result["cache_observed_pct"] < 100.0:
            reasons.append("缺少完整Token或缓存usage证据")
        elif (result["kv_cache_hit_pct"] is None or
              result["kv_cache_hit_pct"] < scenario["prefix_cache_target_pct"]):
            reasons.append(f"实测缓存命中率 {result['kv_cache_hit_pct']} 低于{scenario['prefix_cache_target_pct']}%")
    if result["metrics_incomplete"] or not result["usage_complete"]:
        reasons.append("成功请求缺少完整时延或usage证据")
    return reasons


def finalize_tier_verdict(result, scenario):
    result["reasons"] = contract_violations(scenario, result)
    result["tier_pass"] = not result["reasons"]
    return result


def aggregate(traces, scenario, concurrency, wall_s):
    """失败计入全量成功率；性能指标仅取成功请求，缺失证据不判达标。"""
    total = len(traces)
    expected = concurrency * REQUESTS_PER_CONCURRENCY
    if total != expected:
        raise ValueError(f"档位样本数必须等于并发×4：{total}!={expected}")
    success_rows = [row for row in traces if row["success"]]
    success = len(success_rows)
    errors = Counter(row["error"] or "missing_result" for row in traces if not row["success"])
    input_total = sum(row["prompt_tokens"] or 0 for row in success_rows)
    output_total = sum(row["completion_tokens"] or 0 for row in success_rows)
    cached_total = sum(row["cached_tokens"] or 0 for row in success_rows)
    lat = [row["wall_ms"] for row in success_rows]
    ttft = [row["ttft_ms"] for row in success_rows]
    tpot = [row["tpot_ms"] for row in success_rows]
    success_pct = success * 100.0 / total
    cache_coverage = sum(row["cache_usage_observed"] for row in success_rows) * 100.0 / success if success else 0.0
    cache_pct = cached_total * 100.0 / input_total if input_total else None
    result = {
        "concurrency": concurrency, "expected_requests": expected, "total_requests": total,
        "success_requests": success, "failed_requests": total - success,
        "success_pct": success_pct, "error_pct": 100.0 - success_pct,
        "wall_s": wall_s, "rps": total / wall_s if wall_s > 0 else None,
        "input_tokens_total": input_total, "output_tokens_total": output_total,
        "cached_tokens_total": cached_total,
        "avg_input_tokens": input_total / total, "avg_output_tokens": output_total / total,
        "metrics_sample_count": success,
        "performance_sample_scope": "success; success_rate_denominator=all_planned",
        "requests": total, "error_rate": 100.0 - success_pct,
        "avg_lat_ms": mean(lat), "out_tok_total": output_total, "in_tok_total": input_total,
        "test_duration_s": wall_s, "window_s": wall_s,
        "avg_latency_ms": mean(lat), "p50_ms": percentile(lat, .50),
        "p95_ms": percentile(lat, .95), "p99_ms": percentile(lat, .99),
        "min_ms": min(lat) if lat else None, "max_ms": max(lat) if lat else None,
        "ttft_avg_ms": mean(ttft), "ttft_p95_ms": percentile(ttft, .95),
        "ttft_max_ms": max((v for v in ttft if v is not None), default=None),
        "tpot_avg_ms": mean(tpot), "tpot_p95_ms": percentile(tpot, .95),
        "itl_avg_ms": mean(row["itl_ms"] for row in success_rows),
        # 兼容旧面板：其均值公式分母为全部计划请求，而非仅成功样本。
        # 档位判定不使用这个兼容速率字段。
        "gen_rate_tok_s": (output_total / total / (mean(lat) / 1000)) if mean(lat) else None,
        "total_tok_per_s": (input_total + output_total) / wall_s if wall_s > 0 else None,
        "kv_cache_hit_pct": cache_pct, "cache_observed_pct": cache_coverage,
        "success_usage_pct": cache_coverage, "cache_usage_pct": cache_coverage,
        "usage_complete": all(row["usage_complete"] for row in success_rows),
        "metrics_incomplete": any(row["ttft_ms"] is None or row["tpot_ms"] is None for row in success_rows),
        "errors": dict(errors), "http_5xx_count": errors.get("http_5xx", 0),
        "network_or_timeout_count": errors.get("network_error", 0) + errors.get("timeout", 0),
        "stop_trigger": success_pct < MIN_SUCCESS_PCT,
        "stop_reason": f"成功率 {success_pct:.2f}% < {MIN_SUCCESS_PCT:.2f}%" if success_pct < MIN_SUCCESS_PCT else None,
    }
    result["infrastructure_clean"] = (result["http_5xx_count"] == 0 and
                                      result["network_or_timeout_count"] == 0)
    result["output_contract_match"] = all(
        row["completion_tokens"] == scenario["output_tokens"] for row in success_rows)
    # 聚合核心还是纯数值逻辑；并发校验只有执行器拿到完整测量证据才启用。
    audit_keys = all(row.get("key_index") is not None and row.get("start_ts") is not None and
                     row.get("end_ts") is not None for row in traces)
    if audit_keys:
        return audit_concurrency(result, scenario, traces, concurrency)
    return finalize_tier_verdict(result, scenario)


def audit_concurrency(result, scenario, traces, concurrency):
    """用时间戳证实在途峰值，并核对固定Key分片；24列旧审计缺少证据时拒绝复用。"""
    measurement = [row for row in traces if row.get("phase") == "measurement"]
    expected = concurrency * REQUESTS_PER_CONCURRENCY
    if not measurement or any(row.get("start_ts") is None or row.get("end_ts") is None
                              for row in measurement):
        result.update(nominal_concurrency=concurrency, observed_concurrency=None,
                      observed_key_concurrency=None, key_request_counts=None,
                      concurrency_audit_pass=False)
        result = finalize_tier_verdict(result, scenario)
        result["reasons"].append("逐请求时间戳不足，不能验证真实在途并发")
        result["tier_pass"] = False
        return result
    # [start, end)区间的端点稳定排序避免同时刻上一个请求结束、下一个开始的虚假重叠。
    events = sorted((float(value), 0 if kind == "end" else 1)
                    for row in measurement
                    for kind, value in (("start", row["start_ts"]), ("end", row["end_ts"])))
    active, observed = 0, 0
    for _, kind in events:
        active += 1 if kind == 1 else -1
        observed = max(observed, active)
    key_counts = Counter(row.get("key_index") for row in measurement)
    key_peaks = []
    for key_index in sorted(key_counts):
        key_events = sorted((float(value), 0 if kind == "end" else 1)
                            for row in measurement if row.get("key_index") == key_index
                            for kind, value in (("start", row["start_ts"]), ("end", row["end_ts"])))
        peak, active = 0, 0
        for _, kind in key_events:
            active += 1 if kind == 1 else -1
            peak = max(peak, active)
        key_peaks.append(peak)
    # 时间戳+固定槽位决定真实并发；有限宽度的mock也必须为每档构造可复现的饱和信号。
    audit_pass = observed == concurrency and sum(key_peaks) == concurrency
    finalize_tier_verdict(result, scenario)
    reasons = list(result["reasons"])
    if not audit_pass:
        reasons.append(f"真实在途并发{observed}不等于名义并发{concurrency}")
    if not key_counts:
        reasons.append("测量请求缺少Key分片")
    expected_workers = result.get("key_worker_counts")
    if expected_workers is None:
        expected_workers = [concurrency // len(key_counts)] * len(key_counts) if key_counts else []
    if key_peaks != expected_workers:
        reasons.append(f"每Key在途峰值{key_peaks}与分配槽位{expected_workers}不一致")
    if [key_counts[i] for i in sorted(key_counts)] != [value * 4 for value in expected_workers]:
        reasons.append("每Key请求分配与槽位×4不一致")
    if any(value <= 0 or sum(expected_workers) != concurrency for value in expected_workers):
        reasons.append("Key槽位必须与总并发相等且每Key至少一个")
    if len(measurement) != expected or len(key_counts) > concurrency:
        reasons.append("测量请求数或Key分片无效")
    result.update(nominal_concurrency=concurrency, observed_concurrency=observed,
                  observed_key_concurrency=key_peaks, key_worker_counts=expected_workers,
                  key_request_counts=[key_counts[i] for i in sorted(key_counts)],
                  concurrency_audit_pass=audit_pass and len(measurement) == expected and
                                         key_peaks == expected_workers and
                                         [key_counts[i] for i in sorted(key_counts)] == [value * 4 for value in expected_workers])
    result["reasons"] = reasons
    result["tier_pass"] = not reasons
    return result


def init_audit(path):
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE request_trace (
        request_index INTEGER PRIMARY KEY, key_index INTEGER, phase TEXT,
        start_ts REAL, end_ts REAL, wall_ms REAL, ttft_ms REAL, tpot_ms REAL,
        itl_ms REAL, prompt_tokens INTEGER, completion_tokens INTEGER,
        cached_tokens INTEGER, success INTEGER, error TEXT, error_detail TEXT,
        http_status INTEGER, finish_reason TEXT, done_seen INTEGER,
        usage_complete INTEGER, cache_usage_observed INTEGER,
        response_chars INTEGER, response_sha256 TEXT)""")
    db.execute("CREATE TABLE audit_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.commit()
    return db


def write_audit(db, trace):
    columns = list(trace)
    db.execute("INSERT INTO request_trace VALUES (" + ",".join("?" * len(columns)) + ")",
               [trace[key] for key in columns])
    db.commit()


def read_audit(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        rows = [dict(row) for row in db.execute(
            "SELECT * FROM request_trace ORDER BY CASE WHEN phase = 'warmup' THEN 0 ELSE 1 END, request_index")]
        meta = dict(db.execute("SELECT key, value FROM audit_meta"))
    finally:
        db.close()
    for row in rows:
        for key in ("success", "done_seen", "usage_complete", "cache_usage_observed"):
            row[key] = bool(row[key])
        if row["wall_ms"] is None and row["start_ts"] is not None and row["end_ts"] is not None:
            row["wall_ms"] = (row["end_ts"] - row["start_ts"]) * 1000.0
    return meta, rows


def public_scenario(scenario):
    return dict(scenario)


def atomic_json(path, payload):
    tmp = path + ".pending"
    with open(tmp, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def prepare_input_contract(scenario, runtime):
    """校准、正式执行共用同一份输入合同，避免两处容错逻辑漂移。"""
    entry = runtime.setdefault("inputs", {}).get(scenario["id"])
    if entry is not None:
        return entry
    calibration = (runtime.get("calibration") or {}).get(scenario["id"]) or {}
    scale = calibration.get("final_input_scale", 1.0)
    if runtime.get("no_calibrated_guard"):
        scale = (runtime.get("input_scales") or {}).get(scenario["id"], 1.0)
    if scale <= 0:
        raise ValueError("输入校准比例必须为正")
    entry = {
        "scenario_id": scenario["id"], "input_scale": scale,
        "prefix_ratio": float(calibration["prefix_ratio"] if scenario["prefix_cache_target_pct"]
                              else runtime.get("prefix_ratio", .90)),
        "seed": 20261123,
    }
    if calibration.get("generation_sha256"):
        entry["generation_sha256"] = calibration["generation_sha256"]
    if calibration.get("server_prompt_tokens") is not None:
        entry["server_prompt_tokens"] = calibration["server_prompt_tokens"]
    runtime["inputs"][scenario["id"]] = entry
    return entry


class TierMessages:
    """按索引共享不可变文本，不复制完整100K前缀；无缓存请求保留逐请求重排。"""
    def __init__(self, samples, expected, cache=False):
        self.samples = samples
        self.expected = expected
        self.cache = cache

    def __len__(self):
        return self.expected

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(self.expected))]
        if index < 0:
            index += self.expected
        if not 0 <= index < self.expected:
            raise IndexError(index)
        sample = self.samples[index % CACHE_VARIANTS] if self.cache else self.samples[index]
        return sample

    def fingerprint(self):
        digest = hashlib.sha256()
        digest.update(json.dumps({"expanded_sequence": self.expected,
                                  "cache_reuse": self.cache, "tail_variants": CACHE_VARIANTS},
                                 sort_keys=True).encode("utf-8"))
        for sample in self.samples:
            digest.update(hashlib.sha256(json.dumps(sample, ensure_ascii=False, sort_keys=True).encode("utf-8")).digest())
        return digest.hexdigest()


def _build_tier_messages(scenario, expected, runtime, cache_name="_message_cache"):
    if runtime.get("allow_offline"):
        globals()["_Encoding"] = _OfflineEncoding()
    cache = runtime.setdefault(cache_name, {})
    if cache_name == "_message_cache" and len(cache) >= 2:
        current_key = (scenario["id"], expected)
        stale = next((key for key in cache if key[:2] != current_key), next(iter(cache)))
        cache.pop(stale)
    input_entry = prepare_input_contract(scenario, runtime)
    key = (scenario["id"], expected, input_entry["input_scale"], input_entry["prefix_ratio"],
           input_entry.get("generation_sha256", ""))
    if key not in cache:
        cached = bool(scenario["prefix_cache_target_pct"])
        count = min(expected, CACHE_VARIANTS) if cached else expected
        samples = [build_messages(scenario, i, runtime["topics"], runtime["tail"],
                                  input_entry["prefix_ratio"], input_entry["input_scale"])
                   for i in range(count)]
        if input_entry.get("generation_sha256"):
            actual_sha = hashlib.sha256(samples[0][0]["content"].encode("utf-8")).hexdigest()
            if actual_sha != input_entry["generation_sha256"]:
                raise ValueError("最终输入指纹与服务端校准探针不一致；拒绝正式请求")
        cache[key] = TierMessages(samples, expected, cached)
    return cache[key]


def _warmup_messages(scenario, runtime):
    expected = int(scenario.get("cache_warmups") or runtime["cache_warmups"])
    return _build_tier_messages(scenario, expected, runtime, cache_name="_warmup_message_cache")


def calibration_probes(scenario, runtime):
    cache = runtime.setdefault("_probe_cache", {})
    input_entry = prepare_input_contract(scenario, runtime)
    key = (scenario["id"], input_entry["input_scale"], input_entry["prefix_ratio"],
           input_entry.get("generation_sha256", ""))
    if key not in cache:
        cache[key] = [build_messages(scenario, i, runtime["topics"], runtime["tail"],
                                    input_entry["prefix_ratio"], input_entry["input_scale"])
                      for i in range(2)]
    return cache[key]


def allocate_keys(keys, concurrency, key_limit):
    """选择最多可整除本档的不同Key，低并发用一部分Key，高并发逐步启用全部Key。"""
    if not keys or len(keys) != len(set(keys)):
        raise ValueError("Key池必须非空且互不重复")
    if key_limit <= 0 or concurrency <= 0:
        raise ValueError("并发和Key分摊阈值必须为正")
    supported = [count for count in range(1, min(len(keys), concurrency) + 1) if concurrency % count == 0]
    if not supported:
        raise ValueError(f"并发c{concurrency}不能被可用不同Key整除，需协调均衡分配，不得标签轮转")
    count = max(supported)
    workers = concurrency // count
    if workers > key_limit:
        raise ValueError(f"请求侧资源不足以执行c{concurrency}：{len(keys)}个不同Key、"
                         f"每Key分摊阈值{key_limit}；请增加Key或经确认调整分摊参数；这并不代表模型上限")
    return list(keys[:count]), [workers] * count


def run_tier(scenario, runtime, concurrency, request_fn=None):
    """真实生产默认异步流式I/O；request_fn只供逐槽同步Mock与恢复回归使用。"""
    expected = concurrency * REQUESTS_PER_CONCURRENCY
    if (runtime.get("_offline_simulation") or runtime.get("_offline_request_wrapper")) and not runtime.get("allow_offline"):
        raise RuntimeError("离线模拟/包装请求只允许用于显式离线回归")
    if runtime.get("_offline_simulation"):
        runtime["_current_concurrency"] = concurrency
    tier_dir = os.path.join(runtime["results_dir"], scenario["id"], f"c{concurrency}")
    os.makedirs(tier_dir, exist_ok=True)
    audit_path = os.path.join(tier_dir, "requests.db")
    if os.path.exists(audit_path):
        raise FileExistsError("本档已有审计库，请先完整读取归档；禁止覆盖或删除原始证据")
    os.makedirs(runtime["results_dir"], exist_ok=True)
    key_limit = int(runtime.get("key_limit", 128))
    keys, worker_counts = allocate_keys(runtime.get("api_keys") or [], concurrency, key_limit)
    messages = _build_tier_messages(scenario, expected, runtime)
    fingerprints = [hashlib.sha256(key.encode("utf-8")).hexdigest() for key in keys]
    db = init_audit(audit_path)
    metadata = {
        "contract": "mobile-perf-v2", "scenario": json.dumps(public_scenario(scenario), ensure_ascii=False),
        "model": scenario["model"], "concurrency": str(concurrency), "planned_requests": str(expected),
        "input_fingerprint": messages.fingerprint() if isinstance(messages, TierMessages) else hashlib.sha256(json.dumps(messages, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest(),
        "input_scale": str(runtime["inputs"][scenario["id"]].get("input_scale")),
        "t_start": str(time.time()), "warmups_included": "false",
        "input_contract": json.dumps(runtime["inputs"][scenario["id"]], ensure_ascii=False, sort_keys=True),
        "key_count": str(len(keys)), "key_limit": str(key_limit),
        "key_worker_counts": json.dumps(worker_counts), "key_fingerprints": json.dumps(fingerprints),
    }
    db.executemany("INSERT INTO audit_meta VALUES (?,?)", metadata.items())
    db.commit()
    db.close()
    warmups = []
    if scenario["prefix_cache_target_pct"]:
        warmup_messages = _warmup_messages(scenario, runtime)
        if request_fn is not None and not runtime.get("_offline_simulation") and not runtime.get("_offline_request_wrapper"):
            def warm_one(i):
                row = request_fn(runtime["url"], keys[i % len(keys)], scenario["model"],
                                 warmup_messages[i], scenario["output_tokens"], scenario["read_timeout_s"], i, i % len(keys))
                row["phase"] = "warmup"
                row["request_index"] = WARMUP_INDEX_BASE + i
                return row
            with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
                warmups = list(pool.map(warm_one, range(int(runtime["cache_warmups"]))))
        else:
            import asyncio
            async def warm_all():
                async def one(i):
                    if runtime.get("_offline_simulation"):
                        row = await runtime["_offline_simulation"](warmup_messages[i], scenario, i, i % len(keys), time.perf_counter())
                    elif runtime.get("_offline_request_wrapper"):
                        import asyncio
                        request_fn = runtime["_offline_request_wrapper"]
                        row = await asyncio.to_thread(request_fn, runtime["url"], keys[i % len(keys)],
                            scenario["model"], warmup_messages[i], scenario["output_tokens"],
                            scenario["read_timeout_s"], i, i % len(keys))
                    else:
                        row = await _async_stream_trace(request_parameters(
                            runtime["url"], keys[i % len(keys)], scenario["model"], warmup_messages[i],
                            scenario["output_tokens"]), scenario["model"], scenario["output_tokens"],
                            scenario["read_timeout_s"], i, i % len(keys))
                    row["phase"] = "warmup"
                    row["request_index"] = WARMUP_INDEX_BASE + i
                    return row
                return await asyncio.gather(*(one(i) for i in range(int(runtime["cache_warmups"]))))
            warmups = asyncio.run(warm_all())
        db = sqlite3.connect(audit_path)
        for row in warmups:
            write_audit(db, row)
        db.close()
    measurement_start = time.perf_counter()
    if request_fn is not None and not runtime.get("_offline_simulation") and not runtime.get("_offline_request_wrapper"):
        peak, peak_keys, completed = _run_sync_shards(
            scenario, runtime, concurrency, messages, keys, worker_counts, audit_path, request_fn)
    else:
        import asyncio
        peak, peak_keys, completed = asyncio.run(_async_tier(
            scenario, runtime, concurrency, messages, keys, worker_counts, audit_path))
    wall_s = time.perf_counter() - measurement_start
    if completed != expected or peak != concurrency or peak_keys != worker_counts:
        raise RuntimeError(f"收集/在途审计失败：{completed}/c{concurrency}，Key峰值{peak_keys}")
    metadata.update(observed_key_concurrency=json.dumps(peak_keys), observed_concurrency=str(peak),
                    complete="true", measured_requests=str(completed), wall_s=str(wall_s))
    db = sqlite3.connect(audit_path)
    db.executemany("INSERT OR REPLACE INTO audit_meta VALUES (?,?)", metadata.items())
    db.commit()
    db.close()
    _, traces = read_audit(audit_path)
    measurement = [row for row in traces if row["phase"] == "measurement"]
    summary = aggregate(measurement, scenario, concurrency, wall_s)
    if not summary["concurrency_audit_pass"]:
        raise RuntimeError("真实时间窗与计划槽位不一致，拒绝生成准出结论")
    summary.update(key_count=len(keys), key_fingerprints=fingerprints,
                   key_limit=key_limit, observed_key_concurrency=peak_keys)
    output = {
        "contract": "mobile-perf-v2", "scenario": public_scenario(scenario),
        "concurrency": concurrency, "wall_s": wall_s, "summary": summary, "warmups": warmups,
        "audit_db": os.path.basename(audit_path), "audit_rows": expected + len(warmups),
        "warmup_count": len(warmups), "completed": True,
        "input_fingerprint": metadata["input_fingerprint"],
    }
    atomic_json(os.path.join(tier_dir, "result.json"), output)
    print(f"  [{scenario['id']}/c{concurrency}] {completed}/{expected} "
          f"success={summary['success_pct']:.2f}% TTFT={summary['ttft_avg_ms']}ms "
          f"TPOT={summary['tpot_avg_ms']}ms cache={summary['kv_cache_hit_pct']}% "
          f"peak={peak} pass={summary['tier_pass']}", flush=True)
    return output


def tier_mock(delay=0.02, stale_peak=False, failure_at=None, stagger=False):
    """固定四槽的离线服务端模拟；使用真实异步并发，不预先拼装重叠时间戳。"""
    async def simulation(messages, scenario, index, key_index, start):
        import asyncio
        row = trace_for_mock(index, key_index, scenario)
        started = time.time()
        if failure_at is not None and index >= failure_at:
            row.update(success=False, error="http_4xx")
        await asyncio.sleep(delay + (0.003 if stagger else 0))
        row.update(end_ts=time.time(), wall_ms=(time.time() - started) * 1000,
                   ttft_ms=delay * 10, tpot_ms=1.0)
        return row
    return simulation


def trace_for_mock(index, key_index, scenario):
    row = empty_trace(index, key_index)
    row.update(start_ts=time.time(), end_ts=None, success=True, http_status=200, prompt_tokens=1000,
               completion_tokens=scenario["output_tokens"], cached_tokens=900,
               cache_usage_observed=True, usage_complete=True, done_seen=True,
               finish_reason="length")
    return row


def utc_iso(ts=None):
    return datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc).isoformat()
