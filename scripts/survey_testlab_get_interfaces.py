"""Exercise every GET in the captured running OpenAPI without mutating entities."""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/tmp/testlab-http-acceptance"
BASE = "http://127.0.0.1:8200"
API_PREFIXES = ("/api/v2/", "/api/testlab/", "/api/auth/", "/api/modules")


def safe_body_preview(body) -> str:
    if isinstance(body, dict):
        if "detail" in body:
            return str(body["detail"])[:700]
        return "<json>"
    return str(body)[:300]


async def main() -> int:
    document = json.loads((OUT / "openapi.json").read_text(encoding="utf-8"))
    project_name = f"GET巡查-{uuid4().hex[:10]}"
    work = OUT / f"get-survey-{uuid4().hex[:10]}"
    work.mkdir()
    async with httpx.AsyncClient(base_url=BASE, timeout=8, trust_env=False) as client:
        creation = await client.post("/api/v2/projects", json={"name": project_name, "description": "本轮只读巡查专用"})
        creation.raise_for_status()
        project_id = creation.json()["data"]["identifier"]
        rows = []
        try:
            for raw_path, operations in document["paths"].items():
                if "get" not in operations or not raw_path.startswith(API_PREFIXES):
                    continue
                path = re.sub(r"\{project_identifier\}", project_id, raw_path)
                path = re.sub(r"\{(?:resource_path|file_path|filename|skill_name)\}", "not-found.json", path)
                path = re.sub(r"\{[^}]+\}", "00000000-0000-0000-0000-000000000000", path)
                params = {}
                for parameter in operations["get"].get("parameters", []):
                    if parameter.get("in") != "query" or not parameter.get("required"):
                        continue
                    name = parameter["name"]
                    if name in {"project_id", "project_identifier", "project_uuid"}:
                        params[name] = project_id
                    elif name == "module":
                        params[name] = "api"
                    else:
                        schema = parameter.get("schema", {})
                        params[name] = 1 if schema.get("type") in {"integer", "number"} else 0 if schema.get("type") == "boolean" else "acceptance"
                try:
                    response = await client.get(path, params=params)
                    try:
                        body = response.json()
                    except ValueError:
                        body = response.text
                    expected_rejection = (raw_path == "/api/auth/openai-codex/callback" and response.status_code == 409)
                    category = ("expected_rejection" if expected_rejection else
                                "success" if 200 <= response.status_code < 300 else
                                "not_found" if response.status_code == 404 else
                                "validation" if response.status_code == 422 else
                                "denied" if response.status_code in {401, 403} else
                                "server_error" if response.status_code >= 500 else "other")
                    # Resource IDs used in the sweep are intentionally absent. A
                    # declared 404 is valid routing; 5xx is never hidden as a miss.
                    passed = category in {"success", "not_found", "validation", "denied", "expected_rejection"}
                    row = {"path": raw_path, "resolvedPath": path, "status": response.status_code,
                           "category": category, "passed": passed, "detail": safe_body_preview(body)}
                except Exception as error:
                    row = {"path": raw_path, "resolvedPath": path, "status": 0,
                           "category": "transport_error", "passed": False, "detail": str(error)[:700]}
                rows.append(row)
                print(("PASS" if row["passed"] else "FAIL"), row["status"], raw_path, row["category"], row["detail"][:180], flush=True)

        finally:
            deleted = await client.delete(f"/api/v2/projects/{project_id}")
            assert deleted.status_code in {200, 204}, deleted.text[:500]
    failures = [row for row in rows if not row["passed"]]
    counts = {}
    for row in rows:
        counts[row["category"]] = counts.get(row["category"], 0) + 1
    report = {"scope": "all GET operations in running OpenAPI; read-only route/error-behavior sweep, not full workflow proof",
              "total": len(rows), "categories": counts, "failed": len(failures),
              "projectCleanup": True, "results": rows}
    (work / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("GET_SURVEY", json.dumps({key: value for key, value in report.items() if key != "results"}, ensure_ascii=False), flush=True)
    print("EVIDENCE", work / "results.json", flush=True)
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
