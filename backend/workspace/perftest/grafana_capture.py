# -*- coding: utf-8 -*-
"""从 Grafana(Prometheus) 采服务端实测数据，与压测客户端数据交叉对账

为什么需要：压测机侧只能看到"客户端视角"（发了多少并发、收到多少 token）。
Grafana 侧能看到"服务端视角"：真实在跑的请求数、KV 池水位、是否触发 retract、
预填充排队时间、缓存命中率。两者对不上就说明中间有环节失真（网关排队/限流/统计口径）。

指标（sglang 指标名经 /api/v1/label/__name__/values 实测确认，2026-11-06）:
  sglang:num_running_reqs           服务端实际在跑请求数（对照客户端并发）
  sglang:num_queue_reqs             排队等待的请求
  sglang:token_usage                KV 池使用率 0~1
  sglang:max_total_num_tokens       KV 池容量（tokens/副本）
  sglang:gen_throughput             解码吞吐 tok/s（服务端视角）
  sglang:cache_hit_rate             前缀缓存命中率 0~1
  sglang:time_to_first_token_seconds_{sum,count}  服务端 TTFT
  sglang:queue_time_seconds_{sum,count}           预填充排队时间
  sglang:inter_token_latency_seconds_{sum,count}  服务端 ITL/TPOT
  sglang:num_retracted_reqs / num_paused_reqs     饱和时的重算/暂停信号

用法:
    python grafana_capture.py --pending      # 只采还没有采集文件的场景（看守每轮调用）
    python grafana_capture.py --all          # 全量重采
    python grafana_capture.py --sid S-DS-SOAK
    python grafana_capture.py --pending --dry   # 只看会采哪些

产物: sweep/grafana_capture/<SID>.json（原样保留逐 15s 采样点，可离线重算，不受 Prometheus 保留期影响）
"""
from __future__ import annotations

import argparse
import glob
import http.cookiejar
import io
import json
import os
import sys
import tarfile
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from creds import ssh_client  # noqa: E402

CRED_FILE = os.path.join(HERE, "monitor", ".grafana_cred.json")
OUT_DIR = os.path.join(HERE, "sweep", "grafana_capture")
SUMMARY_DIR = os.path.join(OUT_DIR, "_summaries")
R_RESULTS = "/root/perftest/all_v2/results"
STEP = 15          # 采样步长（秒）
RAMP_S = 45        # 每档开头剔除的爬坡时间

MODEL_LABEL = {
    "DS": "deepseek-v4.1-flash",
    "GLM": "glm-5.3",
    "KIMI": "kimi-k3",
    "QWEN": "qwen3.8-27b",
}

# name -> (PromQL 模板, 取值方式)
METRICS = {
    "run_reqs":   ('sum(sglang:num_running_reqs{{model_name="{m}"}})'),
    "queue_reqs": ('sum(sglang:num_queue_reqs{{model_name="{m}"}})'),
    "kv_usage":   ('max(sglang:token_usage{{model_name="{m}"}})'),
    "kv_pool":    ('max(sglang:max_total_num_tokens{{model_name="{m}"}})'),
    "gen_tok_s":  ('sum(sglang:gen_throughput{{model_name="{m}"}})'),
    "cache_hit":  ('avg(sglang:cache_hit_rate{{model_name="{m}"}})'),
    "ttft_ms":    ('sum(increase(sglang:time_to_first_token_seconds_sum{{model_name="{m}"}}[1m]))'
                   ' / sum(increase(sglang:time_to_first_token_seconds_count{{model_name="{m}"}}[1m])) * 1000'),
    "queue_ms":   ('sum(increase(sglang:queue_time_seconds_sum{{model_name="{m}"}}[1m]))'
                   ' / sum(increase(sglang:queue_time_seconds_count{{model_name="{m}"}}[1m])) * 1000'),
    "itl_ms":     ('sum(increase(sglang:inter_token_latency_seconds_sum{{model_name="{m}"}}[1m]))'
                   ' / sum(increase(sglang:inter_token_latency_seconds_count{{model_name="{m}"}}[1m])) * 1000'),
    "retract":    ('sum(sglang:num_retracted_reqs{{model_name="{m}"}})'),
    "paused":     ('sum(sglang:num_paused_reqs{{model_name="{m}"}})'),
}


def log(msg):
    print(f"[{time.strftime('%F %T')}] {msg}", flush=True)


class Grafana:
    def __init__(self):
        cred = json.load(open(CRED_FILE, encoding="utf-8"))
        self.base = cred["base"].rstrip("/")
        self.uid = cred["ds_uid"]
        cj = http.cookiejar.CookieJar()
        # 内网 Grafana 必须绕开系统代理（环境里有 http_proxy=127.0.0.1:62190，
        # urllib 默认会走代理 → 连 10.99.134.3 直接 WinError 10060）
        self.op = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(cj),
        )
        body = json.dumps({"user": cred["user"], "password": cred["pass"]}).encode()
        self.op.open(urllib.request.Request(
            self.base + "/login", data=body, headers={"Content-Type": "application/json"}), timeout=25).read()

    def qrange(self, expr, start, end):
        """返回 [(ts, value)]；取第一条序列。"""
        qs = urllib.parse.urlencode({"query": expr, "start": int(start), "end": int(end), "step": STEP})
        url = f"{self.base}/api/datasources/proxy/uid/{self.uid}/api/v1/query_range?{qs}"
        with self.op.open(urllib.request.Request(url), timeout=60) as r:
            js = json.loads(r.read().decode())
        res = js.get("data", {}).get("result", [])
        if not res:
            return []
        out = []
        for ts, val in res[0].get("values", []):
            try:
                v = float(val)
            except (TypeError, ValueError):
                continue
            if v != v or v in (float("inf"), float("-inf")):
                continue
            out.append((float(ts), v))
        return out


def fetch_summaries(force=False):
    """把远端各场景 sweep_summary.json 拉到本地（很小），供定位每档时间窗。"""
    os.makedirs(SUMMARY_DIR, exist_ok=True)
    if not force and glob.glob(os.path.join(SUMMARY_DIR, "*.json")):
        return
    cmd = (f"cd {R_RESULTS} && find . -maxdepth 2 -name sweep_summary.json -print0 "
           f"| tar --null -T - -czf -")
    cli = ssh_client(timeout=30)
    try:
        _, out, _ = cli.exec_command(cmd, timeout=300)
        data = out.read()
    finally:
        cli.close()
    if not data:
        return
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile():
                continue
            name = m.name.lstrip("./").replace("\\", "/")
            sid = name.split("/")[0]
            if not sid.startswith("S-"):
                continue
            fh = tf.extractfile(m)
            if fh is None:
                continue
            open(os.path.join(SUMMARY_DIR, f"{sid}.json"), "wb").write(fh.read())


def capture_one(g: Grafana, sid, summary):
    model_key = sid.split("-")[1] if len(sid.split("-")) > 2 else ""
    ml = MODEL_LABEL.get(model_key)
    tiers = summary.get("tiers") or []
    if not ml or not tiers:
        return None
    t0 = min(float(t.get("t_start") or 0) for t in tiers) - 30
    t1 = max(float(t.get("t_end") or 0) for t in tiers) + 30
    if t1 <= t0:
        return None

    series = {}
    for name, tpl in METRICS.items():
        try:
            series[name] = g.qrange(tpl.format(m=ml), t0, t1)
        except Exception as e:
            log(f"  {sid} 指标 {name} 查询失败: {type(e).__name__} {e}")
            series[name] = []

    def stat(name, a, b, mode):
        vals = [v for ts, v in series.get(name, []) if a <= ts <= b]
        if not vals:
            return None
        return round(max(vals) if mode == "max" else sum(vals) / len(vals), 3)

    out_tiers = []
    for t in tiers:
        a = float(t.get("t_start") or 0) + RAMP_S
        b = float(t.get("t_end") or 0)
        if b - a < 15:
            a = float(t.get("t_start") or 0)
        srv = {}
        for name in METRICS:
            srv[f"{name}_avg"] = stat(name, a, b, "avg")
            srv[f"{name}_max"] = stat(name, a, b, "max")
        out_tiers.append({
            "conc": t.get("concurrency"),
            "t_start": t.get("t_start"), "t_end": t.get("t_end"),
            "client_status": t.get("status"),
            "server": srv,
            "samples": len([1 for ts, _ in series.get("run_reqs", []) if a <= ts <= b]),
        })

    return {
        "sid": sid, "model_key": model_key, "model_label": ml,
        "captured_at": time.strftime("%F %T"),
        "window": [t0, t1], "step": STEP, "ramp_s_excluded": RAMP_S,
        "tiers": out_tiers,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pending", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--sid", default="")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--refresh-summaries", action="store_true")
    a = ap.parse_args()

    os.makedirs(OUT_DIR, exist_ok=True)
    fetch_summaries(force=a.refresh_summaries)

    summaries = {}
    for fp in glob.glob(os.path.join(SUMMARY_DIR, "*.json")):
        sid = os.path.basename(fp)[:-5]
        try:
            summaries[sid] = json.load(open(fp, encoding="utf-8"))
        except Exception:
            continue
    if a.sid:
        todo = [a.sid] if a.sid in summaries else []
    elif a.all:
        todo = sorted(summaries)
    else:
        todo = sorted(s for s in summaries
                      if not os.path.exists(os.path.join(OUT_DIR, f"{s}.json")))
    if not todo:
        log("没有待采集场景（全部已采）")
        return 0
    log(f"待采集 {len(todo)} 个场景: {', '.join(todo[:6])}{' ...' if len(todo) > 6 else ''}")
    if a.dry:
        return 0

    g = Grafana()
    ok = 0
    for sid in todo:
        try:
            data = capture_one(g, sid, summaries[sid])
        except Exception as e:
            log(f"  {sid} 采集异常 {type(e).__name__}: {e}")
            continue
        if not data:
            log(f"  {sid} 跳过（无模型标签或无档位窗口）")
            continue
        fp = os.path.join(OUT_DIR, f"{sid}.json")
        json.dump(data, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        ok += 1
        log(f"  {sid} ✓ {len(data['tiers'])} 档")
    log(f"采集完成 {ok}/{len(todo)} → {OUT_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
