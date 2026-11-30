"""压测脚本生成与落盘

为 perf_scenarios 生成可独立运行的压测脚本(确定性模板渲染,不经 LLM),
落盘到 settings.perf_workspace_root/<project_identifier>/<PS-NNN>/perf_test.py,
script_path 字段记录相对 perf_workspace_root 的路径。

llm 类别渲染 EvalScope 驱动脚本(见 perf_evalscope),business 渲染 Locust+pytest+allure
套件(locustfile.py + perf_test.py,见 perf_locust),agent 用下方 asyncio+httpx 模板。
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.perf_test import PerfScenario

logger = logging.getLogger(__name__)

SCRIPT_NAME = "perf_test.py"

_SCRIPT_TEMPLATE = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""压测脚本: @@NAME@@ (@@IDENTIFIER@@)

由测试平台根据业务场景配置自动生成,可独立运行:
    pip install httpx
    python perf_test.py

参数集中在下方 CONFIG/THRESHOLDS,按需调整后直接执行。
"""

import asyncio
import json
import time

import httpx

CATEGORY = "@@CATEGORY@@"
CONFIG = json.loads(@@CONFIG_JSON@@)
THRESHOLDS = json.loads(@@THRESHOLDS_JSON@@)

samples = []          # (latency_ms, ok, error_type, ttft_ms, tokens)
stop_at = 0.0
budget_lock = None
issued = 0


def percentile(vals, pct):
    if not vals:
        return None
    vals = sorted(vals)
    k = max(0, min(len(vals) - 1, round((pct / 100) * (len(vals) - 1))))
    return round(vals[k], 1)


async def probe_business(client, cfg):
    start = time.perf_counter()
    try:
        kwargs = {}
        if cfg.get("headers"):
            kwargs["headers"] = cfg["headers"]
        if cfg.get("body") not in (None, ""):
            body = cfg["body"]
            if isinstance(body, (dict, list)):
                kwargs["json"] = body
            else:
                kwargs["content"] = str(body)
        resp = await client.request(cfg["method"], cfg["url"], **kwargs)
        ok = resp.status_code < 400
        return ((time.perf_counter() - start) * 1000, ok,
                "" if ok else f"http_{resp.status_code}", None, None)
    except Exception as e:  # noqa: BLE001
        return ((time.perf_counter() - start) * 1000, False, type(e).__name__, None, None)


async def probe_llm(client, cfg):
    url = f"{cfg['base_url']}/chat/completions"
    payload = {
        "model": cfg["model"],
        "messages": [{"role": "user", "content": cfg["prompt"]}],
        "max_tokens": cfg["max_tokens"],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    start = time.perf_counter()
    ttft_ms = None
    tokens = None
    try:
        async with client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code >= 400:
                await resp.aread()
                return ((time.perf_counter() - start) * 1000, False,
                        f"http_{resp.status_code}", None, None)
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                usage = obj.get("usage") or {}
                if usage.get("completion_tokens"):
                    tokens = usage["completion_tokens"]
                if ttft_ms is None:
                    for choice in obj.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content") or delta.get("reasoning_content"):
                            ttft_ms = (time.perf_counter() - start) * 1000
                            break
        return ((time.perf_counter() - start) * 1000, True, "", ttft_ms, tokens)
    except Exception as e:  # noqa: BLE001
        return ((time.perf_counter() - start) * 1000, False, type(e).__name__, None, None)


class AgentSession:
    def __init__(self, client, cfg):
        self.client = client
        self.cfg = cfg
        self.thread_id = None

    async def ensure_thread(self):
        if self.thread_id:
            return self.thread_id
        resp = await self.client.post(
            f"{self.cfg['langgraph_url']}/threads", json={"metadata": {}})
        resp.raise_for_status()
        self.thread_id = resp.json()["thread_id"]
        return self.thread_id

    async def probe(self):
        start = time.perf_counter()
        try:
            tid = await self.ensure_thread()
            body = {
                "assistant_id": self.cfg["graph_id"],
                "input": {"messages": [{"role": "user", "content": self.cfg["message"]}]},
            }
            if self.cfg.get("context"):
                body["context"] = self.cfg["context"]
            resp = await self.client.post(
                f"{self.cfg['langgraph_url']}/threads/{tid}/runs/wait",
                json=body, headers={"x-auth-scheme": "langsmith"})
            ok = resp.status_code < 400
            return ((time.perf_counter() - start) * 1000, ok,
                    "" if ok else f"http_{resp.status_code}", None, None)
        except Exception as e:  # noqa: BLE001
            self.thread_id = None
            return ((time.perf_counter() - start) * 1000, False, type(e).__name__, None, None)


async def worker(idx, cfg):
    global issued
    ramp = cfg.get("ramp_seconds") or 0
    if ramp > 0:
        await asyncio.sleep(ramp * idx / max(cfg["concurrency"], 1))
    timeout = httpx.Timeout(cfg.get("timeout_seconds") or 60, connect=10.0)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        session = AgentSession(client, cfg) if CATEGORY == "agent" else None
        while time.perf_counter() < stop_at:
            async with budget_lock:
                total = cfg.get("total_requests")
                if total and issued >= total:
                    return
                issued += 1
            if CATEGORY == "business":
                sample = await probe_business(client, cfg)
            elif CATEGORY == "llm":
                sample = await probe_llm(client, cfg)
            else:
                sample = await session.probe()
            samples.append(sample)


async def main():
    global stop_at, budget_lock
    cfg = CONFIG
    budget_lock = asyncio.Lock()
    stop_at = time.perf_counter() + cfg.get("duration_seconds", 30)
    print(f"[perf] category={CATEGORY} concurrency={cfg['concurrency']} "
          f"duration={cfg.get('duration_seconds', 30)}s target_total={cfg.get('total_requests')}")
    started = time.perf_counter()
    workers = [asyncio.create_task(worker(i, cfg)) for i in range(cfg["concurrency"])]
    await asyncio.gather(*workers, return_exceptions=True)
    wall_ms = (time.perf_counter() - started) * 1000

    lat = [s[0] for s in samples]
    ok_n = sum(1 for s in samples if s[1])
    total_n = len(samples)
    errors = {}
    for s in samples:
        if not s[1]:
            key = s[2] or "other"
            errors[key] = errors.get(key, 0) + 1
    ttfts = [s[3] for s in samples if s[1] and s[3] is not None]
    tokens = [s[4] for s in samples if s[1] and s[4]]

    print("=" * 60)
    print(f"total={total_n} ok={ok_n} failed={total_n - ok_n} "
          f"error_rate={round((total_n - ok_n) * 100 / total_n, 2) if total_n else 0}%")
    print(f"wall={round(wall_ms)}ms rps={round(total_n / max(wall_ms / 1000, 0.001), 2)}")
    if lat:
        print(f"avg={round(sum(lat) / len(lat), 1)}ms p50={percentile(lat, 50)}ms "
              f"p95={percentile(lat, 95)}ms p99={percentile(lat, 99)}ms "
              f"max={round(max(lat), 1)}ms")
    if ttfts:
        print(f"ttft_avg={round(sum(ttfts) / len(ttfts), 1)}ms ttft_p95={percentile(ttfts, 95)}ms")
    if tokens:
        print(f"completion_tokens_total={sum(tokens)}")
    if errors:
        print(f"errors_by_type={errors}")

    rules = [
        ("p95_ms_max", percentile(lat, 95), "P95 时延 {m}ms > 阈值 {t}ms", lambda m, t: m is not None and m > t),
        ("error_rate_max", round((total_n - ok_n) * 100 / total_n, 2) if total_n else 0,
         "错误率 {m}% > 阈值 {t}%", lambda m, t: m > t),
        ("rps_min", round(total_n / max(wall_ms / 1000, 0.001), 2),
         "吞吐 {m} req/s < 阈值 {t}", lambda m, t: m < t),
        ("ttft_ms_max", round(sum(ttfts) / len(ttfts), 1) if ttfts else None,
         "平均 TTFT {m}ms > 阈值 {t}ms", lambda m, t: m is not None and m > t),
    ]
    failed = []
    for key, m, fmt, violated in rules:
        t = THRESHOLDS.get(key)
        if t in (None, ""):
            continue
        if violated(m, float(t)):
            failed.append(fmt.format(m=m, t=t))
    if failed:
        print("阈值未达标:")
        for reason in failed:
            print(f"  - {reason}")
    else:
        print("阈值判定: 全部通过" if THRESHOLDS else "未配置阈值")


if __name__ == "__main__":
    asyncio.run(main())
'''


def render_script(scenario: PerfScenario, exec_config: dict) -> str:
    """渲染独立压测脚本源码;exec_config 为 normalize_config 后的完整配置"""
    config_literal = json.dumps(json.dumps(exec_config, ensure_ascii=False, indent=2))
    thresholds_literal = json.dumps(json.dumps(scenario.thresholds or {}, ensure_ascii=False, indent=2))
    return (
        _SCRIPT_TEMPLATE
        .replace("@@NAME@@", scenario.name)
        .replace("@@IDENTIFIER@@", scenario.identifier)
        .replace("@@CATEGORY@@", scenario.category)
        .replace("@@CONFIG_JSON@@", config_literal)
        .replace("@@THRESHOLDS_JSON@@", thresholds_literal)
    )


def workspace_root() -> Path:
    # 8002 常在 backend/ 下启动、2026 在仓库根启动:相对路径统一锚定仓库根,避免解析出 backend/backend
    root = Path(settings.perf_workspace_root)
    if not root.is_absolute():
        repo_root = Path(__file__).resolve().parents[3]
        root = repo_root / root
    root.mkdir(parents=True, exist_ok=True)
    return root


def script_relpath(project_identifier: str, scenario_identifier: str, category: str | None = None) -> str:
    from deeptutor.testlab_backend.services.perf_domains import DOMAIN_ROOT_NAMES

    prefix = f"{category}/" if category in DOMAIN_ROOT_NAMES else ""
    return f"{prefix}{project_identifier}/{scenario_identifier}/{SCRIPT_NAME}"


def script_abspath(script_path: str) -> Path:
    from deeptutor.testlab_backend.services.perf_domains import workspace_root_for_script

    return workspace_root_for_script(script_path) / script_path.removeprefix("llm/").removeprefix("business/")


async def write_scenario_script(
    scenario: PerfScenario, project_identifier: str, exec_config: dict | None = None
) -> str:
    """渲染并写盘,返回相对 perf_workspace_root 的路径(回写 scenario.script_path 由调用方负责)

    llm 类别渲染 EvalScope 驱动脚本(perf_evalscope),agent/business 用内建 asyncio+httpx 模板。
    """
    from deeptutor.testlab_backend.services import perf_runner  # 延迟导入避免环

    cfg = exec_config or perf_runner.normalize_config(scenario.category, scenario.config)
    if scenario.category == "llm":
        from deeptutor.testlab_backend.services import perf_capacity
        if perf_capacity.is_capacity(cfg):
            content = perf_capacity.script_text(scenario)
            rel = script_relpath(project_identifier, scenario.identifier, scenario.category)
            path = script_abspath(rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            logger.info("capacity framework binding written: %s", path)
            return rel
        from deeptutor.testlab_backend.services import perf_evalscope

        content = perf_evalscope.render_llm_script(
            scenario.identifier, scenario.name, cfg, scenario.thresholds or {}
        )
        rel = script_relpath(project_identifier, scenario.identifier, scenario.category)
        path = script_abspath(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        logger.info("perf script written: %s", path)
        return rel
    if scenario.category == "business":
        from deeptutor.testlab_backend.services import perf_locust

        # business 走 Locust+pytest+allure 套件(参考开源 api_perf 模式),两文件成套落盘
        files = perf_locust.render_business_scripts(
            scenario.identifier, scenario.name, cfg, scenario.thresholds or {}
        )
        rel = script_relpath(project_identifier, scenario.identifier, scenario.category)
        for filename, content in files.items():
            target = script_abspath(rel).with_name(filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        logger.info("perf locust scripts written: %s", script_abspath(rel))
        return rel
    content = render_script(scenario, cfg)
    rel = script_relpath(project_identifier, scenario.identifier, scenario.category)
    path = script_abspath(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    logger.info("perf script written: %s", path)
    return rel


def delete_scenario_script(script_path: str | None) -> bool:
    if not script_path:
        return False
    path = script_abspath(script_path)
    try:
        resolved = path.resolve()
        from deeptutor.testlab_backend.services.perf_domains import workspace_root_for_script
        if not resolved.is_relative_to(workspace_root_for_script(script_path).resolve()):
            return False
        if resolved.exists():
            # business 场景目录含 locustfile.py/results/allure-results 等多文件,整目录删除;
            # 其他类别仅 perf_test.py 单文件,rmtree 等价且对历史 outputs 同样彻底
            shutil.rmtree(resolved.parent)
            try:
                resolved.parent.parent.rmdir()  # <project>/ 空则一并清
            except OSError:
                pass
            return True
    except OSError:
        logger.warning("delete perf script failed: %s", script_path, exc_info=True)
    return False
