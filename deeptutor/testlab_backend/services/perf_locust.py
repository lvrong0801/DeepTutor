"""business 类别压测脚本渲染(Locust + pytest + allure)

参考开源项目 Performance-Testing/api_perf 的成熟模式:
locustfile.py 定义 HttpUser 单任务 → test_perf.py 用 pytest 驱动 locust headless 子进程、
解析 --csv 聚合行、平台阈值断言(allure 自动挂例) → 末行打印 `PERF_RESULT_JSON::{...}`
供 perf_runner 子进程回收指标(与 perf_evalscope 同一契约)。

两文件成套生成在 <perf_workspace>/<项目>/<PS-NNN>/ 下,可独立运行:`python perf_test.py`
(内部自举 pytest)或 `pytest test_perf.py --alluredir=allure-results`
"""

import json
import logging

logger = logging.getLogger(__name__)

RESULT_PREFIX = "PERF_RESULT_JSON::"

_LOCUSTFILE_TEMPLATE = '''# -*- coding: utf-8 -*-
"""业务场景压测 Locust 任务定义(平台 perf_locust 渲染,不建议手改)

目标:@@NAME@@ (@@IDENTIFIER@@)
"""
import itertools
from locust import HttpUser, between, task

METHOD = @@METHOD_PY@@
URL = @@URL_PY@@
PATH = @@PATH_PY@@
HOST = @@HOST_PY@@
HEADERS = @@HEADERS_PY@@
BODY = @@BODY_PY@@
BODY_IS_JSON = @@BODY_IS_JSON_PY@@
TIMEOUT = @@TIMEOUT_PY@@
DATASET_ROWS = @@DATASET_ROWS_PY@@

_row_cycle = itertools.cycle(DATASET_ROWS) if DATASET_ROWS else None


def _next_body():
    if _row_cycle is None:
        return BODY, BODY_IS_JSON
    row = next(_row_cycle)
    return row, isinstance(row, (dict, list))


class BusinessUser(HttpUser):
    host = HOST
    wait_time = between(0, 0.2)

    @task
    def hit_target(self):
        body, body_is_json = _next_body()
        kwargs = {"headers": HEADERS, "timeout": TIMEOUT,
                  "catch_response": True, "name": f"{METHOD} {PATH}"}
        if body is not None:
            kwargs["json" if body_is_json else "data"] = body
        with self.client.request(METHOD, PATH, **kwargs) as resp:
            if resp.status_code >= 400:
                resp.failure(f"HTTP {resp.status_code}")
'''

_TEST_TEMPLATE = '''# -*- coding: utf-8 -*-
"""业务场景性能测试入口(pytest 驱动 locust headless + allure)

场景:@@NAME@@ (@@IDENTIFIER@@)
独立运行: python perf_test.py   或   pytest perf_test.py --alluredir=allure-results
"""
import csv
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCENE_DIR = Path(__file__).resolve().parent
RESULTS_DIR = SCENE_DIR / "results"
RESULT_PREFIX = "PERF_RESULT_JSON::"

NAME = @@NAME_PY@@
IDENTIFIER = @@IDENTIFIER_PY@@
USERS = @@USERS_PY@@
SPAWN_RATE = @@SPAWN_RATE_PY@@
RUN_TIME = @@RUN_TIME_PY@@
THRESHOLDS = @@THRESHOLDS_PY@@

# locust stats CSV Aggregated 行: 50%/75%/90%/95%/99%/99.9% 等列,数值为 ms


def _run_locust() -> Path:
    shutil.rmtree(RESULTS_DIR, ignore_errors=True)
    RESULTS_DIR.mkdir(exist_ok=True)
    csv_prefix = RESULTS_DIR / "stats"
    cmd = [
        sys.executable, "-m", "locust", "-f", str(SCENE_DIR / "locustfile.py"),
        "--headless", "--users", str(USERS), "--spawn-rate", str(SPAWN_RATE),
        "--run-time", f"{RUN_TIME}s", "--csv", str(csv_prefix), "--only-summary",
    ]
    print(f"[perf] 执行: {' '.join(cmd)}", flush=True)
    started = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=RUN_TIME + 180, cwd=str(SCENE_DIR))
    print(proc.stdout, flush=True)
    if proc.returncode != 0:
        print(proc.stderr, file=sys.stderr, flush=True)
        payload = {"metrics": None, "failures": [],
                   "error": f"locust 退出码 {proc.returncode};输出尾部: {proc.stderr[-300:]}"}
        print(RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)
        raise RuntimeError(payload["error"])
    print(f"[perf] locust 实际压测 {time.time() - started:.1f}s", flush=True)
    stats_csv = Path(f"{csv_prefix}_stats.csv")
    if not stats_csv.exists():
        payload = {"metrics": None, "failures": [], "error": f"未生成 stats CSV: {stats_csv}"}
        print(RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)
        raise RuntimeError(payload["error"])
    return stats_csv


def _aggregate_row(stats_csv: Path) -> dict:
    with open(stats_csv, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("Name") == "Aggregated":
                return row
    payload = {"metrics": None, "failures": [], "error": "stats CSV 中找不到 Aggregated 汇总行"}
    print(RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)
    raise RuntimeError(payload["error"])


def _col(agg: dict, *names: str) -> str:
    for n in names:
        if n in agg and agg[n] != "":
            return agg[n]
    raise KeyError(f"stats CSV 缺少列: {'/'.join(names)};实际列: {list(agg)}")


def _metrics(agg: dict) -> dict:
    total = int(float(_col(agg, "Request Count")))
    failed = int(float(_col(agg, "Failure Count")))
    return {
        "engine": "locust",
        "total_requests": total,
        "success": total - failed,
        "failed": failed,
        "error_rate": round(failed * 100 / total, 2) if total else 0.0,
        "rps": float(_col(agg, "Requests/s", "# reqs/s")),
        "avg_ms": float(_col(agg, "Average Response Time", "Average")),
        "min_ms": float(_col(agg, "Min Response Time", "Min")),
        "p50_ms": float(_col(agg, "50%")),
        "p95_ms": float(_col(agg, "95%")),
        "p99_ms": float(_col(agg, "99%")),
        "max_ms": float(_col(agg, "Max Response Time", "Max")),
    }


def _check(m: dict) -> list:
    rules = [
        ("p95_ms_max", "p95_ms", lambda v, t: v > t, "P95 时延 {}ms 超过阈值 {}ms"),
        ("error_rate_max", "error_rate", lambda v, t: v > t, "错误率 {}% 超过阈值 {}%"),
        ("rps_min", "rps", lambda v, t: v < t, "吞吐 {} req/s 低于阈值 {}"),
    ]
    failures = []
    for key, metric_key, violates, tpl in rules:
        limit = THRESHOLDS.get(key)
        value = m.get(metric_key)
        if limit is None or value is None:
            continue
        if violates(value, float(limit)):
            failures.append(tpl.format(value, limit))
    return failures


def _collect() -> tuple:
    agg = _aggregate_row(_run_locust())
    metrics = _metrics(agg)
    failures = _check(metrics)
    payload = {"metrics": metrics, "failures": failures, "error": None}
    print(RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)
    print("阈值判定: " + ("; ".join(failures) if failures else ("全部通过" if THRESHOLDS else "未配置阈值")), flush=True)
    return metrics, failures


class TestBusinessPerf:
    """Locust 性能验收(business 场景 @@IDENTIFIER@@)。"""

    def test_perf_thresholds(self):
        _, failures = _collect()
        assert not failures, "阈值违反: " + "; ".join(failures)


if __name__ == "__main__":
    sys.exit(pytest.main([str(Path(__file__).resolve()), "-s", "-q",
                          "--alluredir", str(SCENE_DIR / "allure-results"),
                          "-p", "no:cacheprovider"]))
'''


def render_business_scripts(
    identifier: str,
    name: str,
    config: dict,
    thresholds: dict,
) -> dict[str, str]:
    """渲染 business 场景的 locustfile.py 与 perf_test.py 源码。

    config 为 normalize_config 后的完整配置(business: method/url/headers/body/timeout_seconds 等)。
    """
    from urllib.parse import urlsplit

    url = str(config["url"])
    parts = urlsplit(url)
    host = f"{parts.scheme}://{parts.netloc}"
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query

    body = config.get("body")
    if body in ("", {}):
        body = None
    body_is_json = isinstance(body, (dict, list))

    # 打本平台自身时凭进程级 token 豁免 8002 的 300 req/min 限流;
    # 外部目标收到该未知头无副作用
    from deeptutor.testlab_backend.middleware.rate_limiter import BYPASS_HEADER, BYPASS_TOKEN

    headers = {**(config.get("headers") or {}), BYPASS_HEADER: BYPASS_TOKEN}

    concurrency = int(config.get("concurrency") or 4)
    ramp = int(config.get("ramp_seconds") or 0)
    spawn_rate = max(1.0, round(concurrency / ramp, 2)) if ramp > 0 else float(concurrency)

    locustfile = (
        _LOCUSTFILE_TEMPLATE
        .replace("@@NAME@@", str(name))
        .replace("@@IDENTIFIER@@", identifier)
        .replace("@@METHOD_PY@@", json.dumps(str(config.get("method") or "GET").upper()))
        .replace("@@URL_PY@@", json.dumps(url))
        .replace("@@PATH_PY@@", json.dumps(path))
        .replace("@@HOST_PY@@", json.dumps(host))
        .replace("@@HEADERS_PY@@", repr(headers))
        .replace("@@BODY_PY@@", repr(body))
        .replace("@@BODY_IS_JSON_PY@@", "True" if body_is_json else "False")
        .replace("@@DATASET_ROWS_PY@@", repr(config.get("dataset_rows") or []))
        .replace("@@TIMEOUT_PY@@", repr(float(config.get("timeout_seconds") or 30)))
    )
    test_file = (
        _TEST_TEMPLATE
        .replace("@@NAME@@", str(name))
        .replace("@@IDENTIFIER@@", identifier)
        .replace("@@NAME_PY@@", json.dumps(str(name), ensure_ascii=False))
        .replace("@@IDENTIFIER_PY@@", json.dumps(identifier))
        .replace("@@USERS_PY@@", repr(concurrency))
        .replace("@@SPAWN_RATE_PY@@", repr(spawn_rate))
        .replace("@@RUN_TIME_PY@@", repr(int(config.get("duration_seconds") or 30)))
        .replace("@@THRESHOLDS_PY@@", repr(thresholds or {}))
    )
    return {"locustfile.py": locustfile, "perf_test.py": test_file}
