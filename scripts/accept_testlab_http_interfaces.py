"""Real TestLab HTTP acceptance, with isolated fixtures and no external targets."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/tmp/testlab-http-acceptance"
BASE = "http://127.0.0.1:8200"
API = "/api/v2"


class HealthHandler(BaseHTTPRequestHandler):
    count = 0
    def do_GET(self):
        type(self).count += 1
        payload = json.dumps({"status": "ready", "value": 42}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
    def log_message(self, *_args):
        pass


async def main() -> int:
    work = OUT / uuid4().hex[:12]
    work.mkdir(parents=True)
    sqlite_path = work / "acceptance.sqlite"
    conn = sqlite3.connect(sqlite_path)
    conn.execute("CREATE TABLE proof (answer INTEGER)")
    conn.execute("INSERT INTO proof VALUES (42)")
    conn.commit(); conn.close()
    server = ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    tag = uuid4().hex[:10]
    results: list[dict] = []
    state: dict[str, str] = {}

    async with httpx.AsyncClient(base_url=BASE, timeout=35, trust_env=False) as client:
        async def call(label: str, method: str, path: str, expected=(200,), **kwargs):
            try:
                response = await client.request(method, API + path, **kwargs)
                status = response.status_code
                try:
                    body = response.json()
                except ValueError:
                    body = response.text[:500]
                matched = status in expected
                detail = "" if matched else str(body)[:1400]
                results.append({"label": label, "method": method, "path": path,
                                "status": status, "passed": matched, "detail": detail})
                print(("PASS" if matched else "FAIL"), label, method, path, status, flush=True)
                if detail:
                    print("  ", detail, flush=True)
                return body, status
            except Exception as error:  # transport failures are explicit results
                results.append({"label": label, "method": method, "path": path,
                                "status": 0, "passed": False, "detail": str(error)[:1400]})
                print("FAIL", label, method, path, type(error).__name__, str(error)[:400], flush=True)
                return None, 0

        def need(value, label: str):
            if value is None:
                raise RuntimeError(f"prerequisite missing: {label}")
            return value

        try:
            body, _ = await call("未认证健康", "GET", "/auth/me")
            assert body is None or body.get("authenticated") is True
            await call("错误凭据拒绝", "POST", "/auth/login", (401,), json={"email": "invalid@local.invalid", "password": "not-a-real-account"})
            await call("续期", "POST", "/auth/refresh")
            await call("LangGraph令牌", "GET", "/auth/token")
            await call("退出", "POST", "/auth/logout")

            project, _ = await call("创建独立项目", "POST", "/projects", (201,), json={
                "name": f"HTTP验收-{tag}", "description": "本轮自建，仅测试安全删除",
            })
            pid = need(project, "project")["data"]["identifier"]
            state["project"] = pid
            body, _ = await call("项目详情", "GET", f"/projects/{pid}")
            assert body["data"]["identifier"] == pid
            await call("项目修改", "PATCH", f"/projects/{pid}", json={"description": "本轮写入并复核"})
            await call("文件夹列表", "GET", f"/projects/{pid}/folders")
            await call("公开报告", "GET", f"/projects/{pid}/reports/summary")
            await call("测试运行", "GET", f"/projects/{pid}/test-runs")

            spec = {"openapi": "3.0.0", "info": {"title": "Isolated TestLab API", "version": "1.0.0"},
                    "paths": {"/health": {"get": {"tags": ["acceptance"], "summary": "loopback health",
                    "operationId": "getHealth", "responses": {"200": {"description": "ok"}}}}}}
            imported, _ = await call("导入最小OpenAPI", "POST", "/upload-openapi", (200, 201), json={
                "project_identifier": pid, "file_content": spec, "create_structure": True,
            })
            assert imported is not None and len(imported.get("endpoints", [])) == 1, imported
            listed, _ = await call("API端点列表", "GET", f"/projects/{pid}/api-endpoints")
            matches = [row for row in listed or [] if row.get("path") == "/health" and row.get("method") == "GET"]
            assert len(matches) == 1, f"expected one imported endpoint, got {listed}"
            endpoint_id = matches[0]["id"]
            await call("API端点详情", "GET", f"/api-endpoints/{endpoint_id}")
            await call("不存在API端点", "GET", f"/api-endpoints/{uuid4()}", (404,))

            created, _ = await call("创建场景", "POST", "/scenarios", (201,),
                params={"project_id": pid}, json={"name": f"回环场景-{tag}", "description": "loopback only", "timeout_seconds": 30})
            scenario_id = need(created, "scenario")["id"]
            await call("场景列表", "GET", "/scenarios", params={"project_id": pid})
            await call("场景详情", "GET", f"/scenarios/{scenario_id}")
            step, _ = await call("添加真实步骤", "POST", f"/scenarios/{scenario_id}/steps", (201,), json={
                "endpoint_id": endpoint_id, "name": "GET /health and assert", "step_order": 1,
                "assertions": [{"type": "status", "expected": 200, "operator": "eq"},
                               {"type": "jsonpath", "path": "$.value", "expected": 42, "operator": "eq"}],
            })
            step_id = need(step, "step")["id"]
            await call("步骤列表", "GET", f"/scenarios/{scenario_id}/steps")
            await call("步骤详情", "GET", f"/scenarios/steps/{step_id}")
            await call("修改步骤", "PUT", f"/scenarios/{scenario_id}/steps/{step_id}", json={"name": "health verified"})
            actual, _ = await call("同步真实场景执行", "POST", f"/scenarios/{scenario_id}/execute", json={"base_url": origin, "async_mode": False})
            assert actual is not None and actual.get("status") == "completed", actual
            assert actual["result"]["passed_steps"] == 1 and actual["result"]["failed_steps"] == 0, actual
            await call("场景执行历史", "GET", f"/scenarios/{scenario_id}/runs")
            await call("不存在场景拒绝执行", "POST", f"/scenarios/{uuid4()}/execute", (404,), json={"base_url": origin})

            task, _ = await call("创建调度任务", "POST", f"/projects/{pid}/scheduled-tasks", (200, 201), json={
                "name": f"HTTP调度-{tag}", "module": "api", "target_type": "test_scenarios",
                "target_ids": [scenario_id], "target_config": {"base_url": origin},
                "trigger_type": "interval", "trigger_config": {"days": 3650}, "max_rounds": 1,
            })
            task_id = need(task, "scheduled")["id"]
            await call("调度列表", "GET", f"/projects/{pid}/scheduled-tasks")
            await call("调度目标选项", "GET", f"/projects/{pid}/scheduled-tasks/targets", params={"module": "api"})
            await call("调度修改", "PATCH", f"/projects/{pid}/scheduled-tasks/{task_id}", json={"name": f"HTTP调度复核-{tag}"})
            triggered, _ = await call("调用手动执行", "POST", f"/projects/{pid}/scheduled-tasks/{task_id}/run-now")
            schedule_run_id = need(triggered, "trigger")["schedule_run_id"]
            deadline = monotonic() + 40
            while monotonic() < deadline:
                current, _ = await call("轮次终态", "GET", f"/projects/{pid}/scheduled-tasks/{task_id}/runs/{schedule_run_id}")
                if current and current["status"] != "running":
                    break
                await asyncio.sleep(.3)
            assert current and current["status"] == "passed", current
            assert current["summary"] and current["summary"][0]["status"] == "passed", current
            await call("轮次历史", "GET", f"/projects/{pid}/scheduled-tasks/{task_id}/runs")
            await call("已完成任务拒绝重复启动", "POST", f"/projects/{pid}/scheduled-tasks/{task_id}/run-now", (409,))
            await call("不存在任务", "GET", f"/projects/{pid}/scheduled-tasks/{uuid4()}/runs", (404,))

            infra, _ = await call("注册只读SQLite目标", "POST", f"/projects/{pid}/infra-targets", (201,), json={
                "name": f"local-proof-{tag}", "kind": "sqlite", "database": str(sqlite_path), "allow_write": False,
            })
            target_id = need(infra, "infra")["id"]
            assert infra["password"] == "" and infra["allow_write"] is False
            await call("基础设施列表", "GET", f"/projects/{pid}/infra-targets")
            check, _ = await call("SQLite连接测试", "POST", f"/projects/{pid}/infra-targets/{target_id}/test")
            assert check and check["success"] is True, check
            renamed, _ = await call("基础设施修改", "PATCH", f"/projects/{pid}/infra-targets/{target_id}", json={"description": "只读验收目标"})
            assert renamed["description"] == "只读验收目标"
            await call("非法目标类型拒绝", "POST", f"/projects/{pid}/infra-targets", (400,), json={"name": "invalid", "kind": "invalid"})
            await call("删除自建SQLite目标", "DELETE", f"/projects/{pid}/infra-targets/{target_id}")

            android, _ = await call("创建Android元数据场景", "POST", f"/projects/{pid}/android-tests/scenarios", (200, 201), json={
                "name": f"Android无设备验收-{tag}", "description": "元数据接口，仅无硬件验收",
                "device_id": "emulator-5554", "app_package": "local.acceptance",
            })
            android_id = need(android, "android")["data"]["id"]
            await call("Android场景列表", "GET", f"/projects/{pid}/android-tests/scenarios")
            await call("Android父运行列表", "GET", f"/projects/{pid}/android-tests/runs")
            await call("Android附件列表", "GET", f"/projects/{pid}/android-tests/script-attachments")
            await call("无附件场景禁止绑定", "PUT", f"/projects/{pid}/android-tests/scenarios/{android_id}/script", (400, 404, 422), json={"attachment_id": "not-a-real-attachment"})
            await call("Android运行汇总接口不存在记录", "GET", f"/projects/{pid}/android-tests/runs/{uuid4()}", (404,))

            pentest, _ = await call("创建非执行渗透元数据", "POST", f"/projects/{pid}/pentests", (200, 201), data={
                "name": f"安全元数据-{tag}", "target": origin, "description": "仅元数据，不执行扫描",
            })
            pentest_id = need(pentest, "pentest")["data"]["id"]
            await call("渗透列表", "GET", f"/projects/{pid}/pentests")
            await call("渗透详情", "GET", f"/projects/{pid}/pentests/{pentest_id}")
            await call("渗透报告列表", "GET", f"/projects/{pid}/pentests/{pentest_id}/reports")
            await call("漏洞列表", "GET", f"/projects/{pid}/pentests/{pentest_id}/vulnerabilities")
            await call("渗透元数据修改", "PATCH", f"/projects/{pid}/pentests/{pentest_id}", data={"description": "未执行任何扫描"})

            for name, path in {
                "API案例": f"/projects/{pid}/api-cases", "API套件": f"/projects/{pid}/api-tests",
                "Web套件": f"/projects/{pid}/web-tests", "Web功能": f"/projects/{pid}/web-functions/sub-functions",
                "性能场景": f"/projects/{pid}/perf-scenarios", "性能运行": f"/projects/{pid}/perf-runs",
                "API数据集": f"/projects/{pid}/datasets?module=api", "Web数据集": f"/projects/{pid}/datasets?module=web",
                "性能数据集": f"/projects/{pid}/datasets?module=perf", "用例点": f"/projects/{pid}/testcase/points",
                "用例": f"/projects/{pid}/testcase/cases", "生成任务": f"/projects/{pid}/testcase/tasks",
                "生成批次": f"/projects/{pid}/testcase/analysis-batches", "测试计划": f"/projects/{pid}/test-plans",
                "项目成员": f"/projects/{pid}/members",
            }.items():
                await call(name, "GET", path)
            await call("MCP注册表", "GET", "/mcp-servers")
            await call("技能库", "GET", "/skill-store")
            await call("附件不存在时的下载拒绝", "GET", f"/attachments/{uuid4()}/download", (404,))
            await call("不存在的MCP", "GET", f"/mcp-servers/{uuid4()}", (404,))
            await call("系统用户", "GET", "/users")
            await call("当前用户", "GET", "/auth/me")

            unauthorized, _ = await call("非本项目场景不可读", "GET", f"/scenarios/{uuid4()}", (404,))
            assert unauthorized is not None
            assert HealthHandler.count >= 2, "场景与调度均必须实际访问回环目标"
            results.append({"label": "真实回环请求覆盖", "method": "E2E", "path": origin,
                            "status": 200, "passed": True, "detail": f"health_requests={HealthHandler.count}"})
        except Exception as error:
            results.append({"label": "流程中断", "method": "ASSERT", "path": "acceptance",
                            "status": 0, "passed": False, "detail": f"{type(error).__name__}: {error}"})
            print("ASSERTION_FAILURE", repr(error), flush=True)
        finally:
            if state.get("project"):
                response = await client.delete(f"{API}/projects/{state['project']}", timeout=30)
                cleanup_ok = response.status_code in (200, 204, 404)
                results.append({"label": "清理本轮专用项目", "method": "DELETE", "path": f"/api/v2/projects/{state['project']}",
                                "status": response.status_code, "passed": cleanup_ok, "detail": response.text[:500] if not cleanup_ok else ""})
                print("CLEANUP", response.status_code, flush=True)
    server.shutdown(); thread.join(timeout=10)
    failures = [row for row in results if not row["passed"]]
    report = {"started": "local", "operationCount": len(results), "passed": len(results) - len(failures),
              "failed": len(failures), "projectCleanup": not any(row["label"] == "清理本轮专用项目" and not row["passed"] for row in results),
              "realTarget": "loopback-only", "productionPressure": False, "externalScanning": False,
              "results": results, "failedItems": failures}
    (work / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("ACCEPTANCE_SUMMARY", json.dumps({k: v for k, v in report.items() if k not in {"results", "failedItems"}}, ensure_ascii=False), flush=True)
    print("EVIDENCE", work / "results.json", flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
