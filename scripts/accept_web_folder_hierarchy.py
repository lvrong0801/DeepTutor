"""Exercise second-level Web scenario folders in a disposable local project."""

import asyncio
import json
import sys
from uuid import uuid4

import httpx


async def main():
    base = "http://127.0.0.1:3782/api/v2"
    requested_id = f"NEST-{uuid4().hex[:12]}"
    result = {"requested": requested_id, "steps": []}

    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        async def call(method, path, expected=(200,), **kwargs):
            response = await client.request(method, base + path, **kwargs)
            assert response.status_code in expected, f"{method} {path}: {response.status_code} {response.text[:600]}"
            assert response.headers.get("content-type", "").startswith("application/json")
            return response.json()

        project_id = None
        try:
            project = await call("POST", "/projects", (201,), json={
                "identifier": requested_id, "name": "临时二级目录验收项目-可删除",
            })
            project_id = project["data"]["identifier"]
            root = await call("POST", f"/projects/{project_id}/folders", (201,), json={
                "name": "临时一级目录", "folder_type": "web_test",
            })
            child = await call("POST", f"/projects/{project_id}/folders", (201,), json={
                "name": "临时二级目录", "folder_type": "web_test", "parent_id": root["data"]["id"],
            })
            child_id = child["data"]["id"]
            assert child["data"]["parent_id"] == root["data"]["id"]
            result["steps"].append("一级目录下成功创建二级目录且归属原项目")
            children = await call("GET", f"/projects/{project_id}/folders/{root['data']['id']}/sub-folders")
            assert [item["id"] for item in children["data"]] == [child_id]
            result["steps"].append("展开父目录只返回该二级目录")
            await call("POST", f"/projects/{project_id}/folders", (400,), json={
                "name": "禁止第三级", "folder_type": "web_test", "parent_id": child_id,
            })
            result["steps"].append("第三级目录在服务端被拒绝")
            root_function = await call("POST", f"/projects/{project_id}/web-functions", json={
                "display_name": "一级目录内功能", "name": f"root-{uuid4().hex[:10]}",
                "folder_id": root['data']['id'],
            })
            await call("POST", f"/projects/{project_id}/web-functions/sub-functions", json={
                "function_id": root_function["data"]["id"], "display_name": "一级目录内场景",
                "name": f"root-scene-{uuid4().hex[:10]}", "folder_id": root['data']['id'],
            })
            parent_function = await call("POST", f"/projects/{project_id}/web-functions", json={
                "display_name": "二级目录内功能", "name": f"nested-{uuid4().hex[:10]}", "folder_id": child_id,
            })
            scene = await call("POST", f"/projects/{project_id}/web-functions/sub-functions", json={
                "function_id": parent_function["data"]["id"],
                "display_name": "二级目录内场景",
                "name": f"nested-scene-{uuid4().hex[:10]}",
                "folder_id": child_id,
            })
            for index in range(2):
                await call("POST", f"/projects/{project_id}/web-functions/sub-functions", json={
                    "function_id": parent_function["data"]["id"], "display_name": f"二级目录内第二场景{index}",
                    "name": f"nested-scene-{uuid4().hex[:10]}", "folder_id": child_id,
                })
            counts = await call("GET", f"/projects/{project_id}/folders?folder_type=web_test")
            by_id = {item['id']: item for item in counts['data']}
            assert by_id[root['data']['id']]['total_sub_functions'] == 4, by_id
            child_details = await call("GET", f"/projects/{project_id}/folders/{child_id}")
            assert child_details['data']['total_sub_functions'] == 3, child_details
            result['steps'].append('一级目录显示自身与直属二级目录场景之和；二级目录显示自身场景数')
            scoped = await call("GET", f"/projects/{project_id}/web-functions/sub-functions", params={"folder_id": child_id})
            assert len(scoped["data"]["items"]) == 3
            assert any(item["id"] == scene["data"]["id"] for item in scoped["data"]["items"])
            result["steps"].append("选中二级目录只返回其直接归属的场景")
            result.update(project=project_id, folder_id=child_id, passed=True)
        finally:
            if project_id and "--keep" not in sys.argv:
                deleted = await client.delete(f"{base}/projects/{project_id}")
                assert deleted.status_code == 200, f"临时项目清理失败: {deleted.text[:600]}"
                result["cleanup"] = "passed"
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
