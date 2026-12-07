# -*- coding: utf-8 -*-
"""mulgrade BURST 喧天流量梯度执行器(非官方 burst_runner 的升级)

区别于 burst_runner(每轮 burst ratio 固定)：
  - 从起始 ratio(默认 1.2)起，每轮加 0.3×，直到首档错误率或爬升阈值
  - 通过首个 err> 阈值 时的 ratio 档位数，定位" choke-off 点"

用法:
  python ramp_runner.py plans/S-<MODEL>-BURST.json
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import statistics

for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "all_proxy"):
    os.environ.pop(k, None)
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

RESULT_PREFIX = "RAMP_RESULT_JSON::"


def _chat_once(url, key, model, prompt, max_tokens, timeout=120):
    import urllib.request
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": max_tokens, "temperature": 0.7, "stream": False}).encode()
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


def _push(bucket, lat, in_tok, out_tok, err):
    with _LOCK:
        bucket["n"] += 1
        bucket["lat"].append(lat)
        bucket["in"] += in_tok
        bucket["out"] += out_tok
        if err:
            bucket["errs"][err] = bucket["errs"].get(err, 0) + 1


def agg(b, dur):
    n = b["n"]
    err = sum(b["errs"].values())
    lat = sorted(b["lat"])
    return {
        "requests": n, "errors": err,
        "error_rate": round(err * 100 / n, 3) if n else None,
        "rps": round(n / dur, 3) if dur else None,
        "p50_ms": round(statistics.median(lat), 1) if lat else None,
        "p95_ms": round(lat[int(len(lat) * 0.95)], 1) if lat else None,
        "avg_lat_ms": round(statistics.mean(lat), 1) if lat else None,
        "baseline_in_tok": b["in"], "baseline_out_tok": b["out"],
        "errors_by_type": b["errs"],
    }


def worker(wid, plan, ends_at, state_key, buckets, burst_conc):
    rng = __import__("random").Random(20261104 + wid)
    url, model = plan["url"], plan["model"]
    keys = plan.get("api_keys") or [plan["api_key"]]
    key = keys[wid % len(keys)]
    prompt = plan.get("prompt") or "用三句话解释什么是性能测试"
    max_tokens = int(plan.get("max_tokens") or 128)
    think = tuple(plan.get("think_time") or (0.5, 2.0))
    while time.time() < ends_at:
        sk = state_key()
        if sk is None or sk["idx"] != wid % 100:
            time.sleep(0.25)
            continue
        lat, in_t, out_t, err = _chat_once(url, key, model, prompt, max_tokens)
        _push(buckets.setdefault(sk["phase"], {"n": 0, "lat": [], "in": 0, "out": 0, "errs": {}}),
              lat, in_t, out_t, err)
        time.sleep(rng.uniform(*think))


def main():
    plan_path = sys.argv[1]
    plan = json.load(open(plan_path, encoding="utf-8"))
    sid = plan["sid"]
    water = int(plan["water_conc"])
    start_ratio = float(plan.get("start_ratio") or 1.2)
    step_ratio = float(plan.get("step_ratio") or 0.3)
    max_ratio = float(plan.get("max_ratio") or 4.0)
    err_stop_threshold = float(plan.get("err_stop_threshold") or 1.0)
    base_s = int(plan.get("base_s") or 120)
    burst_s = int(plan.get("burst_s") or 60)
    recovery_s = int(plan.get("recovery_s") or 120)
    burst_conc = int(plan["burst_conc"])

    phase_buckets = {}
    state = {"phase": "idle", "idx": 0}

    def get_state():
        return dict(state)

    phases = [{"idx": 0, "ratio": None, "label": "base"}]
    r = start_ratio
    while r <= max_ratio:
        phases.append({"idx": len(phases), "ratio": r, "label": f"burst_{r:.1f}x"})
        phases.append({"idx": len(phases), "ratio": None, "label": f"recovery_{r:.1f}x"})
        r += step_ratio
    phases.append({"idx": len(phases) - 1, "ratio": None, "label": "tail"})

    def get_cur_idx():
        return state["idx"]

    # 生成线程组
    futures = []
    with ThreadPoolExecutor(max_workers=burst_conc) as pool:
        for wid in range(burst_conc):
            futures.append(pool.submit(worker, wid, plan, time.time() + (base_s + len(phases) * (burst_s + recovery_s)),
                                            get_cur_idx, phase_buckets, burst_conc))

        t_global = time.time()
        seq_idx = 0
        met_err = False
        choke_ratio = None

        while seq_idx < len(phases):
            if seq_idx == 0:
                state["phase"] = "base"
                state["idx"] = 0
                time.sleep(base_s)
                base_final = phase_buckets.get("base", {})
                base_rps = agg_base.get("rps") if (agg_base := phase_buckets.get("base")) else None
            else:
                ph = phases[seq_idx]
                if ph["ratio"] is None:
                    state["phase"] = f"recovery_{ph['label'].split('_')[-1]}"
                    state["idx"] = ph["idx"]
                    time.sleep(recovery_s)
                else:
                    if choke_ratio is not None:
                        break
                    state["phase"] = f"burst_{ph['ratio']:.1f}x"
                    state["idx"] = ph["idx"]
                    time.sleep(burst_s)
                    burst_final = phase_buckets.get(f"burst_{ph['ratio']:.1f}x", {})
                    burst_rps = agg_burst.get("rps") if (agg_burst := burst_final) else None
                    err = agg_burst.get("error_rate") if agg_burst else None
                    if err is not None and err > err_stop_threshold:
                        choke_ratio = ph["ratio"]
                        met_err = True
                        break
            seq_idx += 1

        for f in futures:
            f.cancel()

        seq_len = len(phases)
        base_data = phase_buckets.get("base", {})
        result = {
            "sid": sid, "status": "completed", "model": plan["model"],
            "water_conc": water, "burst_conc": burst_conc,
            "start_ratio": start_ratio, "step_ratio": step_ratio,
            "max_ratio": max_ratio,
            "phases_completed": math.ceil(seq_len / 2) - 1 if seq_len else 0,
            "choke_ratio": choke_ratio,
            "met_err_threshold": met_err,
            "wall_s": round(time.time() - t_global, 1),
            "flat": {
                "base": agg(base_data, base_s),
                "raw_buckets": {ph: agg(bd, burst_s if "burst" in ph else recovery_s)
                                for ph, bd in phase_buckets.items() if ph != "base"},
            },
        }

        for ph, bd in phase_buckets.items():
            if ph == "base":
                continue
            result["flat"][ph] = agg(bd, burst_s if "burst" in ph else recovery_s)

        out_root = plan.get("outputs_dir") or os.path.join(os.path.dirname(os.path.abspath(plan_path)), "..", "results")
        out_dir = os.path.join(out_root, sid)
        os.makedirs(out_dir, exist_ok=True)
        p = os.path.join(out_dir, "ramp.json")
        json.dump(result, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False))
        print("写入:", p)


if __name__ == "__main__":
    main()
