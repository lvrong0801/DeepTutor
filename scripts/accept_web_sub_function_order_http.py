"""Verify the public Web sub-function reorder route in a disposable project."""

import asyncio
import json
from uuid import uuid4

import httpx


BASE_URL = "http://127.0.0.1:3782/api/v2"


async def main():
    suffix = uuid4().hex[:12]
    identifier = f"ORDER-{suffix}"
    requested_identifier = identifier
    result = {"requested_identifier": requested_identifier, "assertions": []}
    project_created = False

    async def call(client, method, path, expected=(200,), **kwargs):
        response = await client.request(method, f"{BASE_URL}{path}", **kwargs)
        assert response.status_code in expected, (
            f"{method} {path} -> {response.status_code}: {response.text[:800]}"
        )
        if response.content:
            return response.json()
        return None

    try:
        async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
            project = await call(client, "POST", "/projects", (200, 201), json={
                "identifier": identifier, "name": "临时排序验收项目-可删除",
            })
            identifier = project["data"]["identifier"]
            result["project"] = identifier
            project_created = True
            function = await call(client, "POST", f"/projects/{identifier}/web-functions", json={
                "display_name": "临时排序验收功能",
                "name": f"order-{suffix}",
            })
            function_id = function["data"]["id"]
            scenes = []
            for index in range(3):
                scene = await call(client, "POST", f"/projects/{identifier}/web-functions/sub-functions", json={
                    "function_id": function_id,
                    "display_name": f"临时排序验收场景-{index}",
                    "name": f"order-scene-{suffix}-{index}",
                    "sort_order": index + 1,
                })
                scenes.append(scene["data"])
            items = [
                {"id": scene["id"], "sort_order": str(scene["sort_order"])}
                for scene in scenes
            ]
            order = await call(client, "PUT", f"/projects/{identifier}/web-functions/sub-functions/order", json={
                "function_id": function_id,
                "items": [items[2], items[0], items[1]],
            })
            confirmed = order["data"]["items"]
            assert [item["id"] for item in confirmed] == [scene["id"] for scene in [scenes[2], scenes[0], scenes[1]]]
            assert [item["sort_order"] for item in confirmed] == [1, 2, 3]
            result["assertions"].append("PUT 200 返回完整且连续的服务端顺序")

            listed = await call(client, "GET", f"/projects/{identifier}/web-functions/sub-functions", params={
                "function_id": function_id, "page_size": 100,
            })
            assert [item["id"] for item in listed["data"]["items"]] == [item["id"] for item in confirmed]
            result["assertions"].append("重新读取确实为反转后的顺序，其他字段无需更改")

            await call(client, "PUT", f"/projects/{identifier}/web-functions/sub-functions/order", (409,), json={
                "function_id": function_id,
                "items": items[:2],
            })
            again = await call(client, "GET", f"/projects/{identifier}/web-functions/sub-functions", params={
                "function_id": function_id, "page_size": 100,
            })
            assert again == listed
            result["assertions"].append("不完整分组的旧版本排序返回409且未改变已保存顺序")
            result["passed"] = True
    finally:
        if project_created:
            async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
                deleted = await client.delete(f"{BASE_URL}/projects/{identifier}")
                assert deleted.status_code == 200, f"临时项目清理失败: {deleted.status_code} {deleted.text[:800]}"
                result["cleanup"] = "passed"
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
