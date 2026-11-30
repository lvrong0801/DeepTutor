# -*- coding: utf-8 -*-
"""对 :8002 /api/v2 各功能域做冒烟检查,输出每个域的可用性。"""
import json
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8002/api/v2"

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def req(method, path, body=None, quiet=False):
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    try:
        with opener.open(r, timeout=20) as resp:
            payload = resp.read()
            return resp.status, payload.decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read(300).decode("utf-8", "ignore")
    except Exception as e:
        return -1, str(e)

status, body = req("GET", "/projects")
print("GET /projects ->", status)
projects = json.loads(body) if status == 200 else []
items = projects.get("items", projects if isinstance(projects, list) else [])
if isinstance(items, dict):
    items = items.get("items", [])
pid = None
if items:
    first = items[0]
    pid = first.get("identifier") or first.get("slug") or first.get("id")
    print("  项目数:", projects.get("total", len(items)), " 首个项目:", pid)
if not pid:
    status, body = req("POST", "/projects", {"name": "smoke-test", "description": "冒烟测试项目"})
    print("POST /projects ->", status, body[:200])
    pid = (json.loads(body).get("data") or {}).get("identifier") or "smoke-test"

domains = [
    ("folders", "GET", f"/projects/{pid}/folders"),
    ("api-tests", "GET", f"/projects/{pid}/api-tests"),
    ("api-endpoints", "GET", f"/projects/{pid}/api-endpoints"),
    ("web-tests", "GET", f"/projects/{pid}/web-tests"),
    ("web-functions", "GET", f"/projects/{pid}/web-functions"),
    ("web-functions/sub", "GET", f"/projects/{pid}/web-functions/sub-functions"),
    ("datasets", "GET", f"/projects/{pid}/datasets"),
    ("testcase/documents", "GET", f"/projects/{pid}/testcase/documents"),
    ("testcase/tasks", "GET", f"/projects/{pid}/testcase/tasks"),
    ("testcase/points", "GET", f"/projects/{pid}/testcase/points"),
    ("testcase/scenarios", "GET", f"/projects/{pid}/testcase/scenarios"),
    ("testcase/analysis-batches", "GET", f"/projects/{pid}/testcase/analysis-batches"),
    ("test-plans", "GET", f"/projects/{pid}/test-plans"),
    ("test-runs", "GET", f"/projects/{pid}/test-runs"),
    ("test-runs/schedules", "GET", f"/projects/{pid}/test-runs/schedules"),
    ("scheduled-tasks", "GET", f"/projects/{pid}/scheduled-tasks"),
    ("scheduled-tasks/targets", "GET", f"/projects/{pid}/scheduled-tasks/targets"),
    ("reports/summary", "GET", f"/projects/{pid}/reports/summary"),
    ("llm-env-profiles", "GET", f"/projects/{pid}/llm-env-profiles"),
    ("infra-targets", "GET", f"/projects/{pid}/infra-targets"),
    ("gpu-monitor/configs", "GET", f"/projects/{pid}/gpu-monitor/configs"),
    ("gpu-monitor/status", "GET", f"/projects/{pid}/gpu-monitor/status"),
    ("perf-scenarios", "GET", f"/projects/{pid}/perf-scenarios"),
    ("perf-runs", "GET", f"/projects/{pid}/perf-runs"),
    ("perf-overview", "GET", f"/projects/{pid}/perf-overview"),
    ("pentests", "GET", f"/projects/{pid}/pentests"),
    ("android-tests/scenarios", "GET", f"/projects/{pid}/android-tests/scenarios"),
    ("skill-store", "GET", "/skill-store/skills"),
    ("mcp-servers", "GET", "/mcp-servers"),
    ("configurations", "GET", "/configurations"),
    ("users", "GET", "/users"),
]

results = []
for name, method, path in domains:
    status, body = req(method, path)
    flag = "OK " if 200 <= status < 300 else ("EMPTY?" if status in (204,) else "FAIL")
    results.append((flag, name, status, body[:160].replace("\n", " ")))

print("\n=== 冒烟结果 ===")
for flag, name, status, body in results:
    print(f"  [{flag}] {name:28s} {status}  {body if flag != 'OK ' else ''}")
