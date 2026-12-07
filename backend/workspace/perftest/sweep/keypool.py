# -*- coding: utf-8 -*-
"""压测专用 API key 池（生产网关 39.107.51.102:50002）

来源: 2026-11-04 17:37 用户下发并发硬限制(单key/总并发), 18:04 增发 2 个压测专用 key。
验证: 2026-11-04 18:05 实测 —— 三个 key 的 GLM-5.3 / Kimi-K3 均通;
     DeepSeek-V4.1-Flash 当日全 key 503(No available channel, 渠道调整中, 研发优化 DS 的动作)。

模型并发硬限制(2026-11-04 17:42 用户核定):
    模型                    单key上限   总并发上限   key池覆盖
    DeepSeek-V4.1-Flash       256         1024       3 key × 256 = 768 < 1024(缺口 256, 差 1 key)
    GLM-5.3                   256          512       3 key × 256 = 768 ≥ 512 ✓
    Kimi-K3                    64          128       3 key × 64  = 192 ≥ 128 ✓
    Qwen3.8-27B               128          256       (暂无专用 key, 备查)

用法: from keypool import KEYS; runner 按 key 轮转/分片发请求。
规范: 压测脚本/报告/日志引用 key 时只写编号(K1/K2/K3), 不落完整 key 明文;
     本文件已改为从 ../creds.py（唯一凭据源）读取, 轮换 key 只改 creds.py 一处。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from creds import API_KEYS, GW_CHAT, MODEL_IDS  # noqa: E402

KEYS = dict(API_KEYS)
GW = GW_CHAT

if __name__ == "__main__":
    # 快速自检: 逐 key 逐模型探活(不动压测; 从本机跑仅验 key 字面)
    import json
    import time
    import urllib.request

    models = list(MODEL_IDS.values())[:3]   # 网关真实 ID（大小写敏感，见 creds.MODEL_IDS）
    for kn in sorted(KEYS):
        row = []
        for m in models:
            body = json.dumps({"model": m, "messages": [{"role": "user", "content": "ping"}],
                               "max_tokens": 1, "stream": False}).encode()
            req = urllib.request.Request(GW, data=body,
                                         headers={"Authorization": f"Bearer {KEYS[kn]}",
                                                  "Content-Type": "application/json"})
            t0 = time.time()
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    row.append(f"{m}: OK({(time.time()-t0)*1000:.0f}ms)")
            except urllib.error.HTTPError as e:
                row.append(f"{m}: HTTP{e.code}")
            except Exception as e:
                row.append(f"{m}: {type(e).__name__}")
        print(f"[{kn}] " + " | ".join(row))
