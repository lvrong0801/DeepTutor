"""Android 一次场景选择对应一个公开父运行和一份明细报告。"""

from __future__ import annotations

import asyncio
import copy
import html
import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.models.android_test import AndroidTestRun, AndroidTestScenario

from . import android_runner
from .test_execution_aggregation import _bounded_runner, _create_run, _normal_item, _stats, _unexecuted, wait

_DEVICE_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}
logger = logging.getLogger(__name__)


def _publish(run: Any, project: Any, children: list[dict]) -> str | None:
    root = android_runner.report_root(project.identifier, run.identifier)
    root.mkdir(parents=True, exist_ok=True)
    runtime_root = android_runner.workspace_root() / "runtime" / project.identifier
    for index, child in enumerate(children):
        original = child.pop("_report_dir", None)
        if not original:
            continue
        source = Path(original).resolve()
        expected = (runtime_root / f"{run.identifier}-S{index + 1:02d}").resolve()
        if source.is_dir() and source == expected:
            destination = root / "artifacts" / f"scenario-{index + 1:02d}"
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(destination))
            if child.get("report_path"):
                filename = Path(child["report_path"]).name
                candidate = next(destination.rglob(filename), None)
                child["report_path"] = candidate.relative_to(android_runner.workspace_root()).as_posix() if candidate else None
            child["artifact_path"] = destination.relative_to(android_runner.workspace_root()).as_posix()
            child["original_report_path"] = child.get("report_path")
        if "error_message" in child and child.get("output_tail") is not None:
            child["raw_output_tail"] = child["output_tail"]
    config = {**(run.execution_config or {}), "scenarios": children}
    (root / "results.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    (root / "junit.xml").write_text(_junit(children), encoding="utf-8")
    rows = []
    for child in children:
        for case in child.get("cases") or []:
            message = html.escape(str(case.get("message") or ""))
            rows.append(
                f"<tr><td>{html.escape(child['scenario_identifier'])} {html.escape(child['name'])}</td>"
                f"<td>{html.escape(case.get('name') or case.get('case_name') or '')}</td>"
                f"<td>{html.escape(case.get('status', ''))}</td>"
                f"<td>{int(case.get('duration_ms') or 0)}</td><td><pre>{message}</pre></td></tr>"
            )
        if child.get("artifact_path"):
            row_path = html.escape(child["artifact_path"])
            rows.append(f"<tr><td colspan='5'>原子附件仅归档：{row_path}。原始 HTML 不冒充本次唯一汇总报告。</td></tr>")
    document = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/><title>Android 测试报告 {html.escape(run.identifier)}</title>
<style>body{{margin:32px;font:14px -apple-system,BlinkMacSystemFont,'Segoe UI','Microsoft YaHei',sans-serif;background:#f8fafc;color:#0f172a}}
section{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:20px;margin-bottom:16px}}table{{border-collapse:collapse;width:100%}}
th,td{{text-align:left;border-bottom:1px solid #e2e8f0;padding:8px;vertical-align:top}}th{{background:#f1f5f9}}
.passed,.completed{{color:#15803d}}.failed,.error{{color:#b91c1c}}.skipped,.cancelled{{color:#64748b}}pre{{white-space:pre-wrap;max-width:620px}}</style></head>
<body><h1>Android 测试报告</h1><section><b>{html.escape(run.identifier)}</b><p>{html.escape((run.execution_config or {}).get('batch_name') or '')}</p>
<p>一次场景选择对应一次公开运行和一份汇总报告；原始 HTML 只作为原子附件归档，不跨运行搜索。</p>
<p>统计：总数 {run.total_tests}，通过 {run.passed_tests}，失败 {run.failed_tests}，跳过 {run.skipped_tests}；状态 {html.escape(run.status)}</p></section>
<section><h2>逐场景、逐用例明细</h2><table><thead><tr><th>场景</th><th>用例</th><th>状态</th><th>耗时(ms)</th><th>信息</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></section><section><h2>原始 JSON 与 JUnit 附件</h2><p>结果文件与本报告同属当前运行目录，可由运行详情读取。</p></section></body></html>"""
    output = root / "index.html"
    temp = root / ".index.tmp"
    temp.write_text(document, encoding="utf-8")
    temp.replace(output)
    return output.relative_to(android_runner.workspace_root()).as_posix()


def _junit(children: list[dict]) -> str:
    import xml.etree.ElementTree as ET
    suite = ET.Element("testsuite", name="Android operation")
    for child in children:
        for case in child.get("cases") or []:
            item = ET.SubElement(suite, "testcase", classname=child["scenario_identifier"],
                                 name=case.get("name") or "未命名用例")
            status = case.get("status")
            if status != "passed":
                node = ET.SubElement(item, "skipped" if status == "skipped" else "failure")
                node.text = str(case.get("message") or "")
    stats = _stats(children)
    for key, value in {"tests": "total", "failures": "failed", "skipped": "skipped"}.items():
        suite.set(key, str(stats[value]))
    return ET.tostring(suite, encoding="unicode")


def _case_counts(child: dict) -> dict:
    """有真实用例时，以用例明细为唯一计数来源，保证 JSON、HTML 和 JUnit 一致。"""
    if not child.get("cases"):
        return child
    counts = {status: sum(case.get("status") == status for case in child["cases"])
              for status in ("passed", "failed", "skipped")}
    child.update(counts, total=sum(counts.values()))
    return child


async def _settle(run: Any, project: Any, results: list[dict], snapshots: list[dict],
                  started: datetime, *, cancelled: bool = False) -> None:
    known = {item["scenario_id"] for item in results}
    for index, snapshot in enumerate(snapshots):
        if snapshot["scenario_id"] in known:
            continue
        results.append(_normal_item({**snapshot, "scenario_index": index}, {
            "status": "cancelled", "skipped": 1, "total": 1,
            "error_message": "用户取消，场景未执行",
            "case_details": [{"name": snapshot["name"], "status": "cancelled",
                              "message": "用户取消，场景未执行"}],
        }))
    results.sort(key=lambda item: item.get("scenario_index") or 0)
    for child in results:
        for case in child.get("cases") or []:
            if case.get("status") in ("pending", "cancelled"):
                case["status"] = "skipped"
        _case_counts(child)
    stats = _stats(results)
    stats["duration_ms"] = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    async with async_session_factory() as db:
        current = await db.get(AndroidTestRun, run.id)
        if not current:
            return
        current.total_tests, current.passed_tests = stats["total"], stats["passed"]
        current.failed_tests, current.skipped_tests = stats["failed"], stats["skipped"]
        current.duration_ms = stats["duration_ms"]
        current.finished_at = datetime.now(timezone.utc)
        current.status = ("cancelled" if cancelled else
                          "failed" if any(c["status"] in ("failed", "error") for c in results) else "completed")
        message = "\n".join(c["error_message"] for c in results if c.get("error_message"))
        if cancelled:
            message = "\n".join(filter(None, ["用户取消；已保留实际完成的部分结果", message]))
        current.error_message = message or None
        current.execution_config = {
            **(current.execution_config or {}), "scenarios": copy.deepcopy(results),
            "cases": [c for i in results for c in i.get("cases") or []],
        }
        await db.commit()
        publish_error = None
        try:
            current.report_path = await asyncio.shield(asyncio.to_thread(_publish, current, project, results))
        except Exception as exc:  # noqa: BLE001
            # 汇总报告失败也要保留已执行明细和数据终态，不能由二次异常卡在 running。
            logger.exception("Android 父运行报告发布失败 run=%s", current.identifier)
            publish_error = f"{type(exc).__name__}: {exc}"
            current.status = "failed"
            current.error_message = "汇总报告发布失败: " + "\n".join(filter(None, [
                current.error_message, publish_error,
            ]))
        current.execution_config = {**(current.execution_config or {}),
                                    "scenarios": copy.deepcopy(results),
                                    "publish_error": publish_error}
        for child in results:
            scenario = await db.get(AndroidTestScenario, UUID(str(child["scenario_id"])))
            if scenario:
                scenario.total_test_runs = int(scenario.total_test_runs or 0) + 1
                scenario.last_run_status = child["status"]
        await db.commit()


async def _execute(run: Any, project: Any, snapshots: list[dict], config: dict) -> None:
    started = datetime.now(timezone.utc)
    entries = []
    skipped = []
    for index, snapshot in enumerate(snapshots):
        meta = {**snapshot, "scenario_index": index}
        if not snapshot.get("script_path"):
            skipped.append(_unexecuted(meta, "该 Android 场景尚未绑定脚本"))
            continue
        identifier = f"{run.identifier}-S{index + 1:02d}"

        async def atomic(snapshot=snapshot, identifier=identifier):
            device = config.get("device_id") or snapshot.get("device_id") or "default"
            key = (str(project.id), device)
            lock = _DEVICE_LOCKS.setdefault(key, asyncio.Lock())
            async with lock:
                raw = await android_runner.execute_android_script(
                    snapshot["script_path"], project.identifier, identifier,
                    device_id=config.get("device_id") or snapshot.get("device_id"),
                    timeout_seconds=int(config.get("timeout", 300)), store_attachment=False,
                )
                return {"stats": {"total": raw["total"], "skipped": raw["skipped"]}, **raw}

        entries.append((meta, atomic))
    completed: list[dict] = []
    try:
        executed = await _bounded_runner(4, entries, on_result=completed.append)
    except asyncio.CancelledError:
        done_ids = {item["scenario_id"] for item in completed}
        results = [*skipped, *completed, *entries_to_cancelled([
            entry for entry in entries if entry[0]["scenario_id"] not in done_ids
        ])]
        await asyncio.shield(_settle(run, project, results, snapshots, started, cancelled=True))
        raise
    results = sorted(skipped + executed, key=lambda item: item.get("scenario_index") or 0)
    await _settle(run, project, results, snapshots, started)


def entries_to_cancelled(entries: list[tuple[dict, Any]]) -> list[dict]:
    return [_normal_item(meta, {
        "status": "cancelled", "skipped": 1, "total": 1, "error_message": "用户取消，场景未执行",
        "case_details": [{"name": meta.get("name") or "Android 场景", "status": "cancelled",
                          "message": "用户取消，场景未执行"}],
    }) for meta, _operation in entries]


async def execute_android_scenarios(db, project, scenarios: list, *, execution_config: dict | None = None) -> dict:
    from .test_execution_aggregation import _identifier
    if not scenarios:
        raise ValueError("至少选择一个 Android 场景")
    options = {key: (execution_config or {}).get(key) for key in ("device_id", "timeout")
               if (execution_config or {}).get(key) is not None}
    snapshots = [{"scenario_id": str(s.id), "scenario_identifier": s.identifier, "scenario_name": s.name,
                  "name": s.name, "script_path": s.script_path, "device_id": s.device_id} for s in scenarios]
    run = AndroidTestRun(project_id=project.id, scenario_id=scenarios[0].id if len(scenarios) == 1 else None,
                         identifier=_identifier("ADR"), status="running", execution_config={
        "scope": "operation", "selected_scenarios": [{k: v for k, v in s.items() if k != "script_path"} for s in snapshots],
        "scenario_count": len(scenarios), "batch_name": " / ".join(s.name for s in scenarios), **options,
    })
    return await _create_run(db, run, _execute(run, project, snapshots, options), None)


__all__ = ["execute_android_scenarios", "wait"]
