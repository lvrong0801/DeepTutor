# -*- coding: utf-8 -*-
"""远端就绪自检（只读探活，1 token 级请求）。在压测机上跑：python3 remote_ready.py"""
import json
import os
import subprocess
import sys
import urllib.request

sys.path.insert(0, "/root/perftest")
from creds import API_KEYS, CONC_LIMITS, GW_BASE, GW_CHAT, MODEL_IDS  # noqa: E402

print("== 1. 网关 /v1/models（逐 key）==")
for kn, k in sorted(API_KEYS.items()):
    req = urllib.request.Request(GW_BASE + "/v1/models",
                                 headers={"Authorization": "Bearer " + k})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            ids = [m["id"] for m in json.load(r).get("data", [])]
        hit = [i for i in ids if any(x in i.lower() for x in ("deepseek", "glm", "kimi", "qwen"))]
        print(f"  {kn}: OK 共{len(ids)}个模型 -> {hit}")
    except Exception as e:
        print(f"  {kn}: FAIL {type(e).__name__} {e}")

print("== 2. 四模型 1-token 冒烟（K1）==")
k = API_KEYS["K1"]
for name, mid in MODEL_IDS.items():
    body = json.dumps({"model": mid, "messages": [{"role": "user", "content": "ping"}],
                       "max_tokens": 1, "temperature": 0}).encode()
    req = urllib.request.Request(GW_CHAT, data=body, headers={
        "Authorization": "Bearer " + k, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            d = json.load(r)
        u = d.get("usage", {})
        print(f"  {name:5} {mid:22} 200 finish={d['choices'][0].get('finish_reason')} "
              f"tok={u.get('prompt_tokens')}->{u.get('completion_tokens')}")
    except Exception as e:
        detail = ""
        if hasattr(e, "read"):
            try:
                detail = e.read().decode()[:160]
            except Exception:
                pass
        print(f"  {name:5} {mid:22} FAIL {getattr(e,'code','')} {detail or e}")

print("== 3. 现场 ==")
for m, n in (("DS", 20), ("GLM", 20), ("KIMI", 19)):
    d = f"/root/perftest/all_v2/plans/{m}"
    c = len([f for f in os.listdir(d) if f.endswith(".json")]) if os.path.isdir(d) else -1
    print(f"  plans/{m}: {c} (期望 {n})")
res = "/root/perftest/all_v2/results"
print(f"  results 目录条目: {len(os.listdir(res)) if os.path.isdir(res) else 'MISSING'}")
out = subprocess.run("ps -eo pid,cmd | grep -E '[t]ier_runner|[s]weep_orchestrator|[a]gent_runner|[r]un_queue_all_v2'",
                     shell=True, capture_output=True, text=True).stdout.strip()
print("  在跑进程:", out if out else "无")
print("== 4. 并发上限 ==")
for kk, v in CONC_LIMITS.items():
    print(f"  {kk}: 单key {v[0]} / 总 {v[1]}")
