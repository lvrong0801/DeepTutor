# -*- coding: utf-8 -*-
"""混合负载执行器(纯 stdlib): 三类工作负载按权重混合, 闭环并发

plan 字段:
  model, url, api_key, sid, conc, duration(默认1800), think_time
  workloads: [{name, weight, prompt, max_tokens}, ...]
默认负载(与原 PS-008/017/031 语义对齐, 但 max_tokens 用新口径):
  短答 60% (prompt 固定, max_tokens=128)
  中答 30% (固定, max_tokens=512)
  长文 10% (固定, max_tokens=4096)
输出 results/<sid>/mixed.json
"""
from __future__ import annotations

import json
import os
import random
import statistics
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

RESULT_PREFIX = "MIXED_RESULT_JSON::"
_LOCK = threading.Lock()

TIMEOUT_MAP = {128: 60, 512: 180, 4096: 600, 8000: 900}


def _chat(url, key, model, prompt, max_tokens):
    body = json.dumps({
        "model": model, "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens, "temperature": 0.7, "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {key}"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_MAP.get(max_tokens, 180)) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            lat = (time.perf_counter() - t0) * 1000
            usage = data.get("usage") or {}
            finish = ((data.get("choices") or [{}])[0]).get("finish_reason")
            return lat, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), finish, None
    except Exception as e:
        return (time.perf_counter() - t0) * 1000, 0, 0, None, \
            ("timeout" if isinstance(e, TimeoutError) else "http")


def _pick(workloads, rng):
    r = rng.random()
    acc = 0.0
    for w in workloads:
        acc += w["weight"]
        if r <= acc:
            return w
    return workloads[-1]


def worker(wid, plan, ends_at, buckets):
    rng = random.Random(20261103 + wid)
    url, model = plan["url"], plan["model"]
    # 2026-11-04 多 key 分片: worker 按 wid 取模分 key(网关按 key 限并发)
    keys = plan.get("api_keys") or [plan["api_key"]]
    key = keys[wid % len(keys)]
    think = tuple(plan.get("think_time") or (0.5, 2.0))
    while time.time() < ends_at:
        w = _pick(plan["workloads"], rng)
        prompt = w.get("prompt") or "用三句话解释什么是性能测试"
        max_tokens = int(w.get("max_tokens") or 128)
        lat, in_t, out_t, finish, err = _chat(url, key, model, prompt, max_tokens)
        with _LOCK:
            b = buckets.setdefault(w["name"], {"n": 0, "lat": [], "in": 0, "out": 0,
                                               "errs": {}, "trunc": 0})
            b["n"] += 1
            b["lat"].append(lat)
            b["in"] += in_t
            b["out"] += out_t
            if finish == "length":
                b["trunc"] += 1
            if err:
                b["errs"][err] = b["errs"].get(err, 0) + 1
        time.sleep(rng.uniform(*think))


def agg(b, dur):
    n = b["n"]
    err = sum(b["errs"].values())
    lat = sorted(b["lat"])
    return {
        "requests": n, "errors": err,
        "error_rate": round(err * 100 / n, 3) if n else None,
        "rps": round(n / dur, 3) if dur else None,
        "avg_lat_ms": round(statistics.mean(lat), 1) if lat else None,
        "p95_ms": round(lat[int(len(lat) * 0.95)], 1) if lat else None,
        "truncated": b["trunc"],
        "input_tokens": b["in"], "output_tokens": b["out"],
        "errors_by_type": b["errs"],
    }


def main():
    plan_path = sys.argv[1]
    plan = json.load(open(plan_path, encoding="utf-8"))
    plan.setdefault("workloads", [
        {"name": "short_128", "weight": 0.6, "max_tokens": 128, "prompt": "用三句话解释什么是性能测试"},
        {"name": "mid_512", "weight": 0.3, "max_tokens": 512, "prompt": "用三句话解释什么是性能测试"},
        {"name": "long_4096", "weight": 0.1, "max_tokens": 4096,
         "prompt": "请写一篇不少于2000字的云计算技术综述, 分段展开, 要有小标题"},
    ])
    duration = int(plan.get("duration") or 1800)
    conc = int(plan["conc"])
    sid = plan["sid"]

    buckets = {}
    ends_at = time.time() + duration
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=conc) as pool:
        futures = [pool.submit(worker, wid, plan, ends_at, buckets) for wid in range(conc)]
        while time.time() < ends_at:
            done_req = sum(x["n"] for x in buckets.values())
            print(f"[mixed] {sid} conc={conc} t={time.time()-t0:.0f}/{duration}s req={done_req}",
                  flush=True)
            time.sleep(60)
        for f in futures:
            f.result(timeout=10)

    elapsed = time.time() - t0
    per_workload = {name: agg(b, elapsed) for name, b in buckets.items()}
    result = {
        "sid": sid, "model": plan["model"], "conc": conc, "duration": duration,
        "wall_s": round(elapsed, 1), "status": "completed",
        "flat": {
            "per_workload": per_workload,
            "total_requests": sum(v["requests"] for v in per_workload.values()),
            "total_errors": sum(v["errors"] for v in per_workload.values()),
            "error_rate": round(sum(v["errors"] for v in per_workload.values())
                                * 100 / max(1, sum(v["requests"] for v in per_workload.values())), 3),
            "total_rps": round(sum(v["requests"] for v in per_workload.values()) / elapsed, 3),
            "total_in_tok": sum(v["input_tokens"] for v in per_workload.values()),
            "total_out_tok": sum(v["output_tokens"] for v in per_workload.values()),
        },
    }
    out_root = plan.get("outputs_dir") or os.path.join(os.path.dirname(os.path.abspath(plan_path)),
                                                       "..", "results")
    out_dir = os.path.join(out_root, sid)
    os.makedirs(out_dir, exist_ok=True)
    p = os.path.join(out_dir, "mixed.json")
    json.dump(result, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False))
    print("写入:", p)


if __name__ == "__main__":
    main()
