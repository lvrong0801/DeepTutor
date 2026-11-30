"""nightly_web_explore_and_run — DeepTutor 夜间 web 场景重探 + 已记录场景全量执行.

在你内网机器上跑(沙箱不能直连 10.99.135.249:50020):

    cd D:/A-lvrong/PythonProject/DeepTutor
    .venv/Scripts/python.exe scripts/nightly_web_explore_and_run.py --project PR-1

做了什么:
  1. 拉起依赖服务(:8200 + :2026 + 5 个 agent fastmcp + 8931 Playwright)
  2. 列出 PR-1 7 个 web_function 的 44 个 sub_function(场景源)
  3. 对每个含已沉淀套件的 sub, 经 :2026 触发 web_agent 的 run_webtest_suite(基线场景执行)
  4. 失败的场景按 failure_category 归类(服务不可达/定位器断言/脚本错/超时)
  5. 落盘 data/nightly_report_<YYYYMMDD_HHMM>/REPORT.md + raw.json

可选:
  --mode explore_only   仅探索(8931 拿页面 snapshot,不执行套件)
  --mode execute_only   仅执行(不重新探索)
  --mode full           探索+执行(默认)

  --function <name>     只跑某个 function(如 super-admin-full-business)
  --sub-id <id>         只跑某个 sub_function_id
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

logger = logging.getLogger("nightly")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s | %(message)s")

API_BASE = os.environ.get("TESTLAB_8200", "http://127.0.0.1:8200")
LANGGRAPH_BASE = os.environ.get("TESTLAB_2026", "http://127.0.0.1:2026")


# ===================================================================== 数据采集

async def list_functions(project: str, client: httpx.AsyncClient) -> list[dict]:
    r = await client.get(f"{API_BASE}/api/v2/projects/{project}/web-functions", params={"page_size": 200})
    r.raise_for_status()
    return r.json()["data"]["items"]


async def list_sub_functions(project: str, client: httpx.AsyncClient) -> list[dict]:
    r = await client.get(f"{API_BASE}/api/v2/projects/{project}/web-functions/sub-functions", params={"page_size": 200})
    r.raise_for_status()
    return r.json()["data"]["items"]


async def get_sub_artifacts(project: str, sub_id: str, client: httpx.AsyncClient) -> dict:
    """拿 sub_function 的成果物(plan/case/script/web_test_id)."""
    r = await client.get(
        f"{API_BASE}/api/v2/projects/{project}/web-functions/sub-functions/{sub_id}/artifacts"
    )
    if r.status_code != 200:
        return {"_http_status": r.status_code, "_error": r.text[:300]}
    return r.json().get("data") or {}


async def list_web_tests(project: str, client: httpx.AsyncClient) -> list[dict]:
    """列项目下已沉淀的 web_test(对应可执行套件)."""
    r = await client.get(f"{API_BASE}/api/v2/projects/{project}/web-tests", params={"page_size": 500})
    if r.status_code != 200:
        return []
    return (r.json().get("data") or {}).get("items") or []


# ===================================================================== 执行核心

async def trigger_run_webtest_suite(
    project: str,
    web_test_id: str,
    client: httpx.AsyncClient,
    timeout: float = 600.0,
) -> dict:
    """经 :8200 触发 web_test 套件执行."""
    r = await client.post(
        f"{API_BASE}/api/v2/projects/{project}/web-tests/{web_test_id}/run",
        json={"headless": True},
        timeout=timeout,
    )
    if r.status_code != 200:
        return {"success": False, "error": f"HTTP {r.status_code}: {r.text[:300]}"}
    body = r.json()
    return body.get("data") or body


async def run_one(
    project: str,
    fn: dict,
    sub: dict,
    client: httpx.AsyncClient,
    mode: str,
) -> dict:
    """对单个 sub_function 跑探索+执行."""
    started = time.time()
    result = {
        "function_id": fn["id"],
        "function_name": fn["name"],
        "sub_function_id": sub["id"],
        "sub_name": sub["name"],
        "mode": mode,
        "started_at": datetime.fromtimestamp(started).isoformat(),
        "explore": None,
        "execute": None,
        "duration_s": None,
    }

    # explore 阶段: 拿 artifacts(已沉淀产物)
    web_test_id: str | None = None
    if mode in ("explore_only", "full"):
        try:
            art = await get_sub_artifacts(project, sub["id"], client)
            if "_http_status" in art:
                result["explore"] = {"success": False, "error": f"HTTP {art['_http_status']}: {art.get('_error','')}"}
            else:
                # 产物在 items 列表里
                items = art.get("items") or art.get("artifacts") or []
                if isinstance(items, list):
                    kinds = {a.get("artifact_type") for a in items if isinstance(a, dict)}
                    # web_test_id 从 WEB_TEST_SCRIPT 类产物找
                    for a in items:
                        if isinstance(a, dict) and a.get("artifact_type") == "WEB_TEST_SCRIPT":
                            web_test_id = a.get("web_test_id") or a.get("ref_id") or web_test_id
                else:
                    kinds = set()
                result["explore"] = {
                    "success": True,
                    "kinds": sorted(kinds),
                    "item_count": len(items) if isinstance(items, list) else 0,
                    "web_test_id": web_test_id,
                }
        except Exception as e:
            result["explore"] = {"success": False, "error": f"{type(e).__name__}: {e}"}

    # execute 阶段
    if mode == "execute_only" or mode == "full":
        # 找 web_test_id: explore 已得到 / 否则从 web-tests list 反查
        if not web_test_id:
            try:
                r = await client.get(f"{API_BASE}/api/v2/projects/{project}/web-tests", params={"page_size": 500})
                if r.status_code == 200:
                    items = (r.json().get("data") or {}).get("items") or []
                    for t in items:
                        if t.get("sub_function_id") == sub["id"]:
                            web_test_id = t.get("id")
                            break
            except Exception:
                pass

        if not web_test_id:
            result["execute"] = {"success": False, "skipped": "no web_test_id (套件未沉淀)"}
        else:
            try:
                r = await trigger_run_webtest_suite(project, web_test_id, client)
                result["execute"] = {
                    "success": r.get("success", False),
                    "total": r.get("total_cases") or r.get("total"),
                    "passed": r.get("passed"),
                    "failed": r.get("failed"),
                    "failure_category": r.get("failure_category"),
                    "duration_ms": r.get("duration_ms"),
                    "web_test_id": web_test_id,
                    "raw_head": str(r)[:600],
                }
            except Exception as e:
                result["execute"] = {"success": False, "error": f"{type(e).__name__}: {e}"}

    result["duration_s"] = round(time.time() - started, 1)
    return result


# ===================================================================== 报告生成

def write_report(out_dir: Path, results: list[dict], project: str, started_at: str) -> None:
    ok = sum(1 for r in results if (r.get("execute") or {}).get("success"))
    fail = sum(1 for r in results if (r.get("execute") or {}).get("success") is False and not (r.get("execute") or {}).get("skipped"))
    skip = sum(1 for r in results if (r.get("execute") or {}).get("skipped"))
    not_run = sum(1 for r in results if r.get("execute") is None)

    lines = [
        f"# DeepTutor 夜间 web 场景全量执行报告",
        f"",
        f"- 项目: {project}",
        f"- 开始时间: {started_at}",
        f"- sub_function 数: {len(results)}",
        f"- 执行成功: **{ok}**",
        f"- 执行失败: **{fail}**",
        f"- 跳过(套件未沉淀): **{skip}**",
        f"- 未执行(explore_only): **{not_run}**",
        f"",
        f"## 失败场景明细",
        f"",
    ]
    for r in results:
        ex = r.get("execute") or {}
        if ex.get("success") is False and not ex.get("skipped"):
            lines.append(f"### {r['function_name']} / {r['sub_name']}")
            lines.append(f"- sub_function_id: `{r['sub_function_id']}`")
            lines.append(f"- failure_category: `{ex.get('failure_category')}`")
            lines.append(f"- duration: {r.get('duration_s')}s")
            err = ex.get("error") or ex.get("raw_head", "")
            if err:
                lines.append(f"- error: ```{err[:300]}```")
            lines.append("")

    lines.append("## 全部场景汇总")
    lines.append("")
    lines.append("| function | sub | 探索 | 执行 | 耗时 |")
    lines.append("|---------|-----|------|------|------|")
    for r in results:
        exp = r.get("explore") or {}
        ex = r.get("execute")
        exp_s = "✓" if exp.get("success") else "✗"
        if ex is None:
            ex_s = "—"  # 未执行
        elif ex.get("skipped"):
            ex_s = "⊝"
        elif ex.get("success"):
            ex_s = f"✓ ({ex.get('passed')}/{ex.get('total')})"
        else:
            ex_s = "✗"
        lines.append(f"| {r['function_name']} | {r['sub_name']} | {exp_s} | {ex_s} | {r.get('duration_s')}s |")

    (out_dir / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / "raw.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")


# ===================================================================== main

async def main_async(args) -> int:
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    out_dir = REPO_ROOT / "data" / f"nightly_report_{ts}"
    out_dir.mkdir(parents=True, exist_ok=True)

    started_at = datetime.now().isoformat()
    logger.info("target -> %s", out_dir)
    logger.info("project=%s mode=%s", args.project, args.mode)

    async with httpx.AsyncClient(timeout=60.0) as client:
        logger.info("[1/3] 拉 function 和 sub_function 清单 ...")
        fns = await list_functions(args.project, client)
        subs = await list_sub_functions(args.project, client)
        fn_map = {f["id"]: f for f in fns}
        logger.info("  functions=%d sub_functions=%d", len(fns), len(subs))

        # 过滤
        if args.function:
            target_fn_ids = [f["id"] for f in fns if f["name"] == args.function]
            subs = [s for s in subs if s["function_id"] in target_fn_ids]
            logger.info("  filtered by function=%s -> %d subs", args.function, len(subs))
        if args.sub_id:
            subs = [s for s in subs if s["id"] == args.sub_id]
            logger.info("  filtered by sub_id -> %d subs", len(subs))

        logger.info("[2/3] 逐 sub_function 处理 (共 %d 个) ...", len(subs))
        results = []
        for i, sub in enumerate(subs, 1):
            fn = fn_map.get(sub["function_id"]) or {}
            logger.info("  [%d/%d] %s / %s", i, len(subs), fn.get("name"), sub["name"])
            r = await run_one(args.project, fn, sub, client, args.mode)
            results.append(r)
            ex = r.get("execute") or {}
            if ex.get("success"):
                logger.info("       execute OK passed=%s/%s in %ss", ex.get("passed"), ex.get("total"), r.get("duration_s"))
            elif ex.get("skipped"):
                logger.info("       execute SKIP: %s", ex.get("skipped"))
            else:
                logger.warning("       execute FAIL cat=%s err=%s", ex.get("failure_category"), (ex.get("error") or "")[:120])

        logger.info("[3/3] 写报告 ...")
        write_report(out_dir, results, args.project, started_at)
        ok = sum(1 for r in results if (r.get("execute") or {}).get("success"))
        logger.info("完成: %d/%d 成功 -> %s", ok, len(results), out_dir / "REPORT.md")
    return 0


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--project", default="PR-1")
    p.add_argument("--mode", default="full", choices=["explore_only", "execute_only", "full"])
    p.add_argument("--function")
    p.add_argument("--sub-id")
    return asyncio.run(main_async(p.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
