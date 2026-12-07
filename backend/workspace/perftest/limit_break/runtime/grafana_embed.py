# -*- coding: utf-8 -*-
"""tier_runner 内嵌的 Grafana 服务端实测采集 (轻量版, 与 grafana_capture.py 不同)

设计:
- 只抓"当前这档"的时间窗 (t_start - RAMP_S 到 t_end)
- 11 项 sglang Prometheus 指标 (与 grafana_capture.METRICS 相同口径)
- 失败 / 凭据缺失 / Grafana 不可达 → 返回 None, 不阻塞 tier_runner 主流程
- 写到 c{conc}.json 的 flat.grafana 字段, 与客户端 flat 平行

凭据: 压测机上 /root/perftest/monitor/.grafana_cred.json
      {base, user, pass, ds_uid}
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import urllib.parse
import urllib.request

# 凭据路径自动适配: 压测机用 /root/perftest/monitor/, 本地用 backend/workspace/perftest/monitor/
_HERE = os.path.dirname(os.path.abspath(__file__))
for _cand in ("/root/perftest/monitor/.grafana_cred.json",
              os.path.join(_HERE, "..", "..", "monitor", ".grafana_cred.json"),
              os.path.join(_HERE, "..", "..", "..", "monitor", ".grafana_cred.json")):
    if os.path.isfile(_cand):
        CRED_FILE = os.path.abspath(_cand)
        break
else:
    CRED_FILE = "/root/perftest/monitor/.grafana_cred.json"  # default (压测机路径)
STEP = 15            # 采样步长 (秒)
RAMP_S = 45          # 与 grafana_capture 一致

MODEL_LABEL = {
    "DS": "deepseek-v4.1-flash",
    "GLM": "glm-5.3",
    "KIMI": "kimi-k3",
    "QWEN": "qwen3.8-27b",
    # Kimi-K3.1-Pro 首次测试, sglang 侧 model_name 规则沿用历史全小写;
    # 若实际标签带版本号 (如 kimi-k3.1-pro-preview), 需修改此处为真实标签
    "KIMI_PRO": "kimi-k3.1-pro",
}

# 与 grafana_capture.METRICS 完全一致的 11 项 PromQL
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


def _model_key(sid: str) -> str | None:
    """S-KIMI-WATER_DS-LIMIT → KIMI"""
    parts = (sid or "").split("-")
    if len(parts) >= 2:
        return parts[1].upper()
    return None


class _Client:
    def __init__(self, cred_path=CRED_FILE):
        cred = json.load(open(cred_path, encoding="utf-8"))
        self.base = cred["base"].rstrip("/")
        self.uid = cred["ds_uid"]
        cj = http.cookiejar.CookieJar()
        # 绕开系统代理 (内网 Grafana 必须, 与 grafana_capture 同坑)
        self.op = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(cj),
        )
        body = json.dumps({"user": cred["user"], "password": cred["pass"]}).encode()
        self.op.open(urllib.request.Request(
            self.base + "/login", data=body,
            headers={"Content-Type": "application/json"}), timeout=25).read()

    def query(self, expr, start, end):
        """保留完整 Prometheus JSON；series/labels 用于节点归属和 KV 占比换算。"""
        qs = urllib.parse.urlencode({"query": expr, "start": int(start),
                                     "end": int(end), "step": STEP})
        url = f"{self.base}/api/datasources/proxy/uid/{self.uid}/api/v1/query_range?{qs}"
        with self.op.open(urllib.request.Request(url), timeout=60) as r:
            js = json.loads(r.read().decode())
        if js.get("status") != "success":
            raise RuntimeError(f"Grafana query failed: {str(js)[:300]}")
        return js

    def qrange(self, expr, start, end):
        res = self.query(expr, start, end).get("data", {}).get("result", [])
        out = []
        for item in res:
            for ts, val in item.get("values", []):
                try:
                    v = float(val)
                except (TypeError, ValueError):
                    continue
                if v != v or v in (float("inf"), float("-inf")):
                    continue
                out.append((float(ts), v))
        return out


GPU_METRICS = {
    "gpu_power_w": "nvidia_smi_power_draw_watts",
    "gpu_power_limit_w": "nvidia_smi_power_limit_watts",
    "gpu_util_ratio": "nvidia_smi_utilization_gpu_ratio",
    "gpu_temp_c": "nvidia_smi_temperature_gpu",
    "gpu_memory_used_bytes": "nvidia_smi_memory_used_bytes",
    "gpu_memory_total_bytes": "nvidia_smi_memory_total_bytes",
    "gpu_power_brake": "nvidia_smi_clocks_event_reasons_hw_power_brake_slowdown",
    "gpu_thermal_slowdown": "nvidia_smi_clocks_event_reasons_sw_thermal_slowdown",
}


def capture_gpu_window(cli: _Client, sid: str, mk: str, ml: str, start: float, end: float) -> dict:
    """GPU 按模型真实 SGLang 实例归属，而非按“当前最高功耗”猜节点。"""
    try:
        raw = cli.query(f'sglang:num_running_reqs{{model_name="{ml}"}}', start, end)
        instances = sorted({s.get("metric", {}).get("instance", "")
                            for s in raw.get("data", {}).get("result", [])})
        if not instances:
            return {"scope": "unknown", "error": "no SGLang instance labels"}
        selector = "|".join(instance.replace("sglang-", "GPU-")
                            for instance in instances)
        out = {"scope": "matched_sglang_hosts_all_8_gpu_physical_observation",
               "model_key": mk, "model_label": ml, "sglang_instances": instances,
               "gpu_instances": sorted({instance.replace("sglang-", "GPU-")
                                        for instance in instances}),
               "mapping_rule": "SGLang sglang-{ip} -> exporter GPU-{ip}; same-host allocation can change, re-probe each tier",
               "network_evidence": "unavailable_model_to_host_tx_rx_mapping; do not add whole-room traffic",
               "series": {}, "summary": {}}
        for name, metric in GPU_METRICS.items():
            expr = f'{metric}{{instance=~"{selector}"}}'
            js = cli.query(expr, start, end)
            out["series"][name] = js.get("data", {}).get("result", [])
            summaries = []
            for item in out["series"][name]:
                vals = [float(v) for ts, v in item.get("values", [])
                        if float(ts) >= start]
                if vals:
                    summaries.append({"labels": item.get("metric", {}), "samples": len(vals),
                                      "avg": round(sum(vals) / len(vals), 6),
                                      "max": round(max(vals), 6)})
            out["summary"][name] = summaries
        return out
    except Exception as exc:
        return {"scope": "unknown", "error": f"{type(exc).__name__}: {exc}"}


def capture_tier_window(sid: str, t_start: float, t_end: float) -> dict | None:
    """抓这档 t_start 到 t_end 时间窗的服务端指标, 返回结构化 dict.
    任何一步失败返回 None (不阻塞 tier_runner)."""
    if not os.path.isfile(CRED_FILE):
        return None
    mk = _model_key(sid)
    ml = MODEL_LABEL.get(mk)
    if not ml:
        return None
    try:
        cli = _Client()
    except Exception:
        return None
    a = float(t_start) + RAMP_S
    b = float(t_end)
    if b - a < 15:
        a = float(t_start)
    out = {"window": {"t_start": t_start, "t_end": t_end,
                      "stat_start": a, "stat_end": b, "step_s": STEP},
           "model_label": ml, "series": {}, "summary": {}, "query_errors": []}
    for name, tpl in METRICS.items():
        # 显式 sum 的 PromQL 已聚合到单序列；Grafana 检错也保留该返回。
        try:
            series = cli.qrange(tpl.format(m=ml), a, b)
        except Exception as exc:
            series = []
            out["query_errors"].append({"metric": name,
                                        "error": f"{type(exc).__name__}: {exc}"})
        out["series"][name] = series
        vals = [v for ts, v in series if a <= ts <= b]
        if vals:
            # max 取极值 (run_reqs/kv/retract/paused); avg 取均值 (latency/throughput)
            mode = "max" if name in ("run_reqs", "queue_reqs", "kv_usage",
                                      "kv_pool", "retract", "paused") else "avg"
            out["summary"][name] = round(max(vals) if mode == "max"
                                          else sum(vals) / len(vals), 3)
        else:
            out["summary"][name] = None
    out["gpu"] = capture_gpu_window(cli, sid, mk, ml, a, b)
    out["limitations"] = ["Kimi request-scoped cache_hit metric returns empty; use raw response usage for client cache evidence.",
                          "GPU observations include all processes on matched hosts, not a per-model hardware counter."]
    return out


if __name__ == "__main__":
    import sys, time
    # 冒烟: python grafana_embed.py S-KIMI-WATER_DS-LIMIT
    sid = sys.argv[1] if len(sys.argv) > 1 else "S-KIMI-WATER_DS-LIMIT"
    t_end = time.time()
    t_start = t_end - 900
    r = capture_tier_window(sid, t_start, t_end)
    if r is None:
        print("capture returned None")
    else:
        print(json.dumps(r["summary"], ensure_ascii=False, indent=2))
