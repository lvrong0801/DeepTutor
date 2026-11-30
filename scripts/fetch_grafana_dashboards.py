#!/usr/bin/env python3
"""从 Grafana 拉取全量 dashboard 元数据 → 生成 web/lib/grafana-dashboards.ts

用法:
  .venv/Scripts/python.exe scripts/fetch_grafana_dashboards.py

凭据来源 (按优先级):
  1. 环境变量 GRAFANA_BASE / GRAFANA_TOKEN / GRAFANA_USER + GRAFANA_PASS
  2. backend/workspace/perftest/monitor/.grafana_cred.json (gitignore)

数据源追加/编辑后重跑一次即可同步 TS 清单。
"""
from __future__ import annotations

import base64
import json
import os
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TS_OUT = REPO_ROOT / "web" / "lib" / "grafana-dashboards.ts"
CRED_FILE = REPO_ROOT / "backend" / "workspace" / "perftest" / "monitor" / ".grafana_cred.json"


def _cred():
    c = {
        "base": os.environ.get("GRAFANA_BASE", "").rstrip("/"),
        "token": os.environ.get("GRAFANA_TOKEN", ""),
        "user": os.environ.get("GRAFANA_USER", ""),
        "pass": os.environ.get("GRAFANA_PASS", ""),
    }
    if CRED_FILE.exists():
        try:
            f = json.loads(CRED_FILE.read_text(encoding="utf-8"))
            for k in ("base", "token", "user", "pass"):
                if not c.get(k) and f.get(k):
                    c[k] = f[k]
        except Exception as e:
            print(f"⚠️ 读 {CRED_FILE} 失败: {e}", file=sys.stderr)
    if not c["base"]:
        sys.exit("❌ 缺 GRAFANA_BASE 或 cred 文件")
    if not (c["token"] or (c["user"] and c["pass"])):
        sys.exit("❌ 缺 GRAFANA_TOKEN 或 GRAFANA_USER+GRAFANA_PASS")
    return c


def _headers(c):
    if c["token"]:
        return {"Authorization": f"Bearer {c['token']}"}
    auth = base64.b64encode(f"{c['user']}:{c['pass']}".encode()).decode()
    return {"Authorization": f"Basic {auth}"}


def categorize(title: str) -> str:
    t = title.lower()
    if "gpu" in t and ("fleet" in t or "cluster" in t or "集群" in t): return "GPU 集群/机队"
    if "gpu" in t and ("node" in t or "节点" in t or "card" in t or "卡" in t or "metric" in t): return "GPU 节点/单卡"
    if "gpu" in t or "nvidia" in t: return "GPU 其他"
    if "sglang" in t: return "SGLang 推理"
    if "vllm" in t: return "vLLM 推理"
    if "llm" in t or "inference" in t: return "LLM 推理综合"
    if "bmc" in t: return "BMC 硬件"
    if "snmp" in t: return "SNMP 网络"
    if "node" in t or "exporter" in t: return "主机 Node"
    if "smg" in t or "网关" in t: return "网关"
    if "squid" in t or "出口" in t or "blackbox" in t or "icmp" in t: return "网络出口"
    if "概览" in title: return "总览"
    return "其他"


def main():
    c = _cred()
    base = c["base"]
    hdr = _headers(c)

    req = urllib.request.Request(f"{base}/api/search?type=dash-db", headers=hdr)
    with urllib.request.urlopen(req, timeout=10) as resp:
        dbs = json.loads(resp.read().decode())

    out = []
    for d in sorted(dbs, key=lambda x: (categorize(x.get("title", "")), x.get("title", ""))):
        title = d.get("title", "")
        out.append({
            "uid": d["uid"],
            "title": title,
            "group": categorize(title),
            "url": d.get("url", ""),
        })

    groups = sorted(set(d["group"] for d in out))
    ts = f"""// Auto-generated from Grafana — total {len(out)} dashboards.
// 更新方式: python scripts/fetch_grafana_dashboards.py
// 若 Grafana 上加了新 dashboard, 重跑脚本刷新本文件。
//
// 嵌入前提: Grafana 服务端 security.allow_embedding = true。
// 若 anonymous 关闭, 浏览器/iframe 必须先登录拿到 grafana_session cookie,
// 否则会被 302 导到 /login。

export interface GrafanaDashboardMeta {{
  uid: string;
  title: string;
  group: string;
  url: string;
}}

export const GRAFANA_BASE = process.env.NEXT_PUBLIC_GRAFANA_BASE || "{base}";

export const GRAFANA_DASHBOARDS: GrafanaDashboardMeta[] = {json.dumps(out, ensure_ascii=False, indent=2)};

export const GRAFANA_GROUPS: string[] = {json.dumps(groups, ensure_ascii=False)};
"""
    TS_OUT.write_text(ts, encoding="utf-8")
    print(f"✅ {len(out)} dashboards → {TS_OUT}")
    for g in groups:
        n = sum(1 for d in out if d["group"] == g)
        print(f"   [{g}] {n} 个")


if __name__ == "__main__":
    main()
