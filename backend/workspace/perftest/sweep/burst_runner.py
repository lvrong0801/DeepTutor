# -*- coding: utf-8 -*-
"""突发流量冲击执行器(纯 stdlib 线程池, 无需 evalscope)

流量曲线:
  [基线 base_conc × base_s] → ×cycles: [突发 burst_conc × burst_s] → [恢复 base_conc × recovery_s]

输出 results/<sid>/burst.json, 并给 AGENT_RESULT_JSON:: 行输出(与 agent_runner 同结构)
plan 字段:
  model, url, api_key, max_tokens, prompt,
  base_conc, base_s, burst_conc, burst_s, recovery_s, cycles, think_time=[lo,hi]
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import threading
import time

from concurrent.futures import ThreadPoolExecutor

for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

RESULT_PREFIX = "BURST_RESULT_JSON::"


def _chat_once(url, key, model, prompt, max_tokens, timeout=120):
    """非流式调用(突发场景关心的是成功/失败与总延迟, 不采 TTFT)"""
    import urllib.request
    body = json.dumps({
        "model": model, "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens, "temperature": 0.7, "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {key}"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            lat = (time.perf_counter() - t0) * 1000
            usage = data.get("usage") or {}
            return lat, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), None
    except Exception as e:
        lat = (time.perf_counter() - t0) * 1000
        kind = "timeout" if isinstance(e, TimeoutError) else "http"
        return lat, 0, 0, kind


_LOCK = threading.Lock()
# 全局状态: 现在处于哪个相位 + 相位起始时间
_state = {"phase": "warmup", "t0": time.time()}


def _push(bucket, lat, in_tok, out_tok, err):
    with _LOCK:
        bucket["n"] += 1
        bucket["lat"].append(lat)
        bucket["in"] += in_tok
        bucket["out"] += out_tok
        if err:
            bucket["errs"][err] = bucket["errs"].get(err, 0) + 1


def worker(wid, plan, ends_at, burst_windows, phase_buckets):
    """闭环: 每 worker 全程存活, 根据当前相位决定是否发请求"""
    rng = __import__("random").Random(20261103 + wid)
    url, model = plan["url"], plan["model"]
    # 2026-11-04 多 key 分片: worker 按 wid 取模分 key(网关按 key 限并发)
    keys = plan.get("api_keys") or [plan["api_key"]]
    key = keys[wid % len(keys)]
    prompt = plan.get("prompt") or "用三句话解释什么是性能测试"
    max_tokens = int(plan.get("max_tokens") or 128)
    think = tuple(plan.get("think_time") or (0.5, 1.5))
    base_c = int(plan.get("base_conc"))
    while time.time() < ends_at:
        ph = _state["phase"]
        # 基线阶段只有前 base_c 个 worker 活跃
        if ph in ("base", "recovery") and wid >= base_c:
            time.sleep(0.25)
            continue
        lat, in_t, out_t, err = _chat_once(url, key, model, prompt, max_tokens)
        _push(phase_buckets.setdefault(ph, {"n": 0, "lat": [], "in": 0, "out": 0, "errs": {}}), lat, in_t, out_t, err)
        time.sleep(rng.uniform(*think))


def agg(b, dur):
    n = b["n"]
    err = sum(b["errs"].values())
    return {
        "requests": n, "errors": err, "error_rate": round(err * 100 / n, 3) if n else None,
        "rps": round(n / dur, 3) if dur else None,
        "p50_ms": round(statistics.median(b["lat"]), 1) if b["lat"] else None,
        "p95_ms": round(sorted(b["lat"])[int(len(b["lat"]) * 0.95)] if b["lat"] else 0, 1),
        "avg_lat_ms": round(statistics.mean(b["lat"]), 1) if b["lat"] else None,
        "input_tokens": b["in"], "output_tokens": b["out"],
        "errors_by_type": b["errs"],
    }


def main():
    plan_path = sys.argv[1]
    plan = json.load(open(plan_path, encoding="utf-8"))
    sid = plan["sid"]
    base_s = int(plan.get("base_s") or 120)
    burst_s = int(plan.get("burst_s") or 60)
    recovery_s = int(plan.get("recovery_s") or 120)
    cycles = int(plan.get("cycles") or 3)
    total_s = base_s + cycles * (burst_s + recovery_s)

    phase_buckets = {}
    ends_at = time.time() + total_s
    burst_c = int(plan["burst_conc"])
    iw = [fut for fut in []]
    t_start = time.time()

    # 依据相位推进状态机
    with ThreadPoolExecutor(max_workers=burst_c) as pool:
        futures = [pool.submit(worker, wid, plan, ends_at, None, phase_buckets)
                   for wid in range(burst_c)]
        t0 = time.time()
        _state["phase"] = "base"; _state["t0"] = t0
        while time.time() < ends_at:
            el = time.time() - t0
            cyc_start = base_s
            if el < base_s:
                _state["phase"] = "base"
            else:
                phase_idx = int((el - base_s) // (burst_s + recovery_s))
                in_cyc = el - (base_s + phase_idx * (burst_s + recovery_s))
                _state["phase"] = "burst" if in_cyc < burst_s else "recovery"
            time.sleep(1)
        for f in futures:
            f.result(timeout=10)

    # 汇总: 爆发窗口 = burst 相的合集, 基线 = base + recovery
    def merge(*names):
        out = {"n": 0, "lat": [], "in": 0, "out": 0, "errs": {}}
        for n in names:
            b = phase_buckets.get(n)
            if not b:
                continue
            out["n"] += b["n"]; out["lat"] += b["lat"]; out["in"] += b["in"]; out["out"] += b["out"]
            for k, v in b["errs"].items():
                out["errs"][k] = out["errs"].get(k, 0) + v
        return out

    b_base = merge("base", "recovery")
    b_burst = merge("burst")
    dur_base = base_s + cycles * recovery_s
    dur_burst = cycles * burst_s

    result = {
        "sid": sid, "status": "completed", "model": plan["model"],
        "base_conc": int(plan["base_conc"]), "burst_conc": burst_c,
        "base_s": base_s, "burst_s": burst_s, "recovery_s": recovery_s, "cycles": cycles,
        "wall_s": round(time.time() - t_start, 1),
        "flat": {
            "baseline": agg(b_base, dur_base),
            "burst": agg(b_burst, dur_burst),
            "degradation_rps": (round(agg(b_burst, dur_burst)["rps"] / agg(b_base, dur_base)["rps"], 3)
                                if agg(b_base, dur_base)["rps"] else None),
        },
    }
    out_root = plan.get("outputs_dir") or os.path.join(os.path.dirname(os.path.abspath(plan_path)),
                                                       "..", "results")
    out_dir = os.path.join(out_root, sid)
    os.makedirs(out_dir, exist_ok=True)
    p = os.path.join(out_dir, "burst.json")
    json.dump(result, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False))
    print("写入:", p)


if __name__ == "__main__":
    main()
