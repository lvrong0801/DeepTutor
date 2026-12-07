# -*- coding: utf-8 -*-
"""Agent 调用形态 单档执行器

用法:
    python agent_runner.py <plan.json> <conc>
输出:
    每档落盘 outputs/<sid>/agent_c<conc>.json, 通过 RESULT_PREFIX 打一行给上层解析

要点:
  - 纯 stdlib(concurrent.futures + urllib), 无需 aiohttp/numpy, 系统 python3 即可跑
  - 每个 worker 持有 3 个会话槽, 闭环多轮追加历史, 真实模拟"前缀缓存命中"的工作负载
  - 定窗 duration 秒(默认 1800s = 30min), 不用 number 卡请求量
  - 探活 health(url, key, model) 失败时退出码 42, 交给 run_agent_water.sh 推迟本档
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import random
import statistics
import sys
import threading
import time
import urllib.request
import urllib.error

# Windows 沙箱代理坑: aiohttp/urllib 都会读环境变量
for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

RESULT_PREFIX = "AGENT_RESULT_JSON::"
WARMUP_S = 600  # 前 10 分钟为 warmup段, 只在全量统计里看, steady 判定剔除


def percentile(vals, p):
    if not vals:
        return 0.0
    v = sorted(vals)
    k = max(0, min(len(v) - 1, int(len(v) * p)))
    return v[k]


# 2026-11-04 生产口径 19 项: stream_chat 额外返回 ITL(相邻内容 chunk 间隔均值 ms),
# agg 新增 min/max 时延、tpot_avg_ms、itl_avg_ms、gen_rate_tok_s、total_tok_per_s


def health(url, key, model, timeout=20):
    """单 token ping 测 3 次: 连续失败说明服务端被占用/挂起"""
    body = json.dumps({"model": model,
                       "messages": [{"role": "user", "content": "ping"}],
                       "max_tokens": 1}).encode("utf-8")
    for _ in range(3):
        req = urllib.request.Request(
            url, data=body,
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status < 400:
                    return True
        except Exception:
            pass
        time.sleep(2)
    return False


def stream_chat(url, key, model, messages, max_tokens, timeout=180):
    """流式调用, 返回 (ttft_ms, total_latency_ms, in_tok, out_tok, cached_tok, err_kind)
    err_kind 为 None 表示成功; 否则为 'http4xx'|'http5xx'|'timeout'|'read'|'parse'
    """
    t0 = time.perf_counter()
    body = json.dumps({
        "model": model, "messages": messages,
        "max_tokens": max_tokens, "temperature": 0.7,
        "stream": True, "stream_options": {"include_usage": True},
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=body,
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json",
                 "Accept": "text/event-stream"})
    ttft = None
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
    evt_ts = []  # 每个内容 chunk 的到达时刻(perf_counter), 用于 ITL
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            if status >= 400:
                json.loads(resp.read().decode("utf-8", "ignore") or "{}")
                return None, None, 0, 0, 0, "http5xx" if status >= 500 else "http4xx", None
            buf = b""
            consumed = 0  # 2026-11-04 修正: 原实现从未消费 buf(每次循环重扫全缓冲),
            # 事件重复解析且无法算 ITL; 现按字节推进只扫新增部分, 行尾不完整留待下轮
            while True:
                chunk = resp.read(4096)
                if not chunk:
                    break
                if ttft is None:
                    ttft = (time.perf_counter() - t0) * 1000
                buf += chunk
                parts = buf[consumed:].split(b"\n")
                consumed += sum(len(p) + 1 for p in parts[:-1])
                for line in parts[:-1]:
                    line = line.strip()
                    if not line.startswith(b"data:"):
                        continue
                    payload = line[5:].strip()
                    if payload.startswith(b"[DONE]"):
                        continue
                    try:
                        data = json.loads(payload.decode("utf-8"))
                    except Exception:
                        continue
                    if "usage" in data and isinstance(data["usage"], dict):
                        u = data["usage"]
                        usage["prompt_tokens"] = u.get("prompt_tokens") or usage["prompt_tokens"]
                        usage["completion_tokens"] = u.get("completion_tokens") or usage["completion_tokens"]
                        usage["cached_tokens"] = (u.get("cached_tokens")
                                                  or (u.get("prompt_cache_hit_tokens") if isinstance(u.get("prompt_cache_hit_tokens"), int) else 0)
                                                  or usage["cached_tokens"])
                    else:
                        evt_ts.append(time.perf_counter())  # 内容 chunk 到达时刻
            lat = (time.perf_counter() - t0) * 1000
            gaps = [(b - a) * 1000 for a, b in zip(evt_ts, evt_ts[1:])]
            itl = statistics.mean(gaps) if gaps else None
            return (ttft or lat, lat, usage["prompt_tokens"], usage["completion_tokens"],
                    usage["cached_tokens"], None, itl)
    except TimeoutError:
        return None, None, 0, 0, 0, "timeout", None
    except urllib.error.URLError:
        return None, None, 0, 0, 0, "read", None
    except Exception:
        return None, None, 0, 0, 0, "parse", None


def make_messages(system, history, user_q):
    msgs = [{"role": "system", "content": system}]
    msgs.extend(history)
    msgs.append({"role": "user", "content": user_q})
    return msgs


def one_worker(wid, plan, corpus, ends_at, max_tokens, think_range, stats, steady_stats):
    """闭环多轮 Agent 调用; stats/steady_stats 是 dict-of-list, 线程安全由 lock 保护.

    2026-11-04 修正: 原实现只跑 3 个会话槽就算完工, 单 worker 在 3-5 分钟后再也不发请求,
    导致 30min 定窗里后 25min 空转(现场表现 alive 归零、steady 段 0 请求)。
    改为 worker 会一直开新会话直到定窗结束。
    """
    url, model = plan["url"], plan["model"]
    # 2026-11-04 多 key 分片: plan 可带 api_keys 列表(网关按 key 限并发),
    # worker 按 wid 取模分 key —— 单 key 并发不超限, 总并发可打到模型上限。
    keys = plan.get("api_keys") or [plan["api_key"]]
    key = keys[wid % len(keys)]
    rng = random.Random(plan.get("seed", 20261103) + wid)
    slot = 0
    while time.time() < ends_at:
        slot += 1
        sess = rng.choice(corpus)
        history = []
        n_turns = sess["turn_target"]
        for ti in range(n_turns):
            if time.time() >= ends_at:
                return
            user_q = sess["turns"][ti % len(sess["turns"])]
            msgs = make_messages(sess["system"], history, user_q)
            ttft, lat, in_tok, out_tok, cached, err, itl = stream_chat(url, key, model, msgs, max_tokens)
            with _LOCK:
                bucket = steady_stats if time.time() >= (ends_at - (plan.get("duration", 1800) - WARMUP_S)) else stats
                # 两类都记: stats 全量 / steady 剔除 warmup 段
                for b in (stats, bucket):
                    if err:
                        b["errs"][err] = b["errs"].get(err, 0) + 1
                        b["n"] += 1
                    else:
                        b["n"] += 1
                        b["ttft"].append(ttft)
                        b["lat"].append(lat)
                        b["in_tok"].append(in_tok)
                        b["out_tok"].append(out_tok)
                        b["cached_tok"].append(cached)
                        if itl is not None:
                            b["itl"].append(itl)
            # 历史回填: 简短摘要, 长度≈真实输出(400 字量级)
            if not err:
                history.append({"role": "user", "content": user_q})
                history.append({"role": "assistant",
                                "content": sess["agent_replies"][ti % len(sess["agent_replies"])] or "(已回应)"})
            # think_time
            time.sleep(rng.uniform(*think_range))


_LOCK = threading.Lock()


def main():
    plan_path, conc = sys.argv[1], int(sys.argv[2])
    plan = json.load(open(plan_path, encoding="utf-8"))
    corpus_path = plan.get("corpus") or ""
    if corpus_path and os.path.exists(corpus_path):
        corpus = json.load(open(corpus_path, encoding="utf-8"))
    else:
        from corpus_synth import generate
        corpus = generate(n_sessions=64, system_scale=int(plan.get("system_scale", 1600)))

    if not health(plan["url"], plan.get("api_key") or (plan.get("api_keys") or [""])[0], plan["model"]):
        print(RESULT_PREFIX + json.dumps({"sid": plan["sid"], "concurrency": conc,
                                        "status": "deferred",
                                        "reason": "health probe failed 3x"}, ensure_ascii=False))
        sys.exit(42)

    duration = int(plan.get("duration") or 1800)
    max_tokens = int(plan.get("max_tokens") or 320)
    think = tuple(plan.get("think_time") or (1.5, 4.0))
    t_start = time.time()
    t_end = t_start + duration

    stats = {"n": 0, "ttft": [], "lat": [], "in_tok": [], "out_tok": [], "cached_tok": [], "itl": [], "errs": {}}
    steady = {"n": 0, "ttft": [], "lat": [], "in_tok": [], "out_tok": [], "cached_tok": [], "itl": [], "errs": {}}

    with cf.ThreadPoolExecutor(max_workers=conc) as pool:
        futures = [pool.submit(one_worker, w, plan, corpus, t_end, max_tokens, think, stats, steady)
                   for w in range(conc)]
        # 主线程每 30s 输出一行 heartbeat(给队列日志)
        while time.time() < t_end:
            alive = sum(1 for f in futures if not f.done())
            n_now = stats["n"]
            print(f"[agent] conc={conc} t={time.time()-t_start:.0f}/{duration}s req={n_now} alive={alive}", flush=True)
            time.sleep(30)
        for f in futures:
            try:
                f.result(timeout=10)
            except Exception:
                pass

    elapsed = time.time() - t_start
    # 稳态段实际跨度: 整窗扣掉前 WARMUP_S 秒。2026-11-04 修正: 原实现 steady 也用整窗 elapsed
    # 做分母, 会把稳态吞吐低估约 1/3, 导致"稳态吞吐跌>10%"误判。
    steady_span = max(1.0, elapsed - WARMUP_S) if duration > WARMUP_S else elapsed

    def agg(b, span=None):
        span = span or elapsed
        n = b["n"]
        errs = sum(b["errs"].values())
        # 每请求派生(生产口径 19 项): TPOT=(时延-TTFT)/(输出tok-1), 生成速率=输出tok/时延
        tpot_q = [(la - tf) / max(1, ot - 1) for la, tf, ot in zip(b["lat"], b["ttft"], b["out_tok"])]
        gen_q = [ot / (la / 1000.0) for la, ot in zip(b["lat"], b["out_tok"]) if la > 0]
        return {
            "requests": n,
            "window_s": round(span, 1),
            "errors": errs,
            "error_rate": round(errs * 100 / n, 3) if n else None,
            "rps": round(n / span, 4) if span else None,
            "avg_lat_ms": round(statistics.mean(b["lat"]), 1) if b["lat"] else None,
            "min_ms": round(min(b["lat"]), 1) if b["lat"] else None,
            "max_ms": round(max(b["lat"]), 1) if b["lat"] else None,
            "p50_ms": round(percentile(b["lat"], 0.5), 1),
            "p95_ms": round(percentile(b["lat"], 0.95), 1),
            "p99_ms": round(percentile(b["lat"], 0.99), 1),
            "ttft_avg_ms": round(statistics.mean(b["ttft"]), 1) if b["ttft"] else None,
            "ttft_p90_ms": round(percentile(b["ttft"], 0.9), 1),
            "ttft_p95_ms": round(percentile(b["ttft"], 0.95), 1),
            "tpot_avg_ms": round(statistics.mean(tpot_q), 2) if tpot_q else None,
            "itl_avg_ms": round(statistics.mean(b["itl"]), 1) if b["itl"] else None,
            "gen_rate_tok_s": round(statistics.mean(gen_q), 1) if gen_q else None,
            "total_tok_per_s": round((sum(b["in_tok"]) + sum(b["out_tok"])) / span, 1) if span else None,
            "in_tok_total": sum(b["in_tok"]),
            "out_tok_total": sum(b["out_tok"]),
            "cached_tok_total": sum(b["cached_tok"]),
            "in_tok_per_s": round(sum(b["in_tok"]) / span, 1) if span else None,
            "out_tok_per_s": round(sum(b["out_tok"]) / span, 1) if span else None,
            "avg_in_tok": round(statistics.mean(b["in_tok"])) if b["in_tok"] else None,
            "avg_out_tok": round(statistics.mean(b["out_tok"])) if b["out_tok"] else None,
            "kv_cache_hit_pct": round(sum(b["cached_tok"]) * 100 / sum(b["in_tok"]), 2) if sum(b["in_tok"]) else None,
            "errors_by_type": b["errs"],
        }

    result = {
        "sid": plan["sid"], "concurrency": conc,
        "status": "completed",
        "duration_planned": duration, "elapsed_s": round(elapsed, 1),
        "wall_s": round(elapsed, 1),
        "max_tokens": int(max_tokens),
        "flat": agg(stats),
        "steady": agg(steady, steady_span),
        "model": plan["model"], "url": plan["url"],
    }
    out_root = plan.get("outputs_dir") or os.path.join(os.path.dirname(os.path.abspath(plan_path)), "results")
    os.makedirs(os.path.join(out_root, plan["sid"]), exist_ok=True)
    out_path = os.path.join(out_root, plan["sid"], f"agent_c{conc}.json")
    json.dump(result, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False))
    print("写入:", out_path)


if __name__ == "__main__":
    main()
