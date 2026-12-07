"""大模型压测(llm 类别)的 EvalScope 驱动:驱动脚本渲染 + 结果解析

llm 场景压测走 EvalScope(evalscope.perf.main.run_perf_benchmark),以子进程方式
执行 workspace/perftest/<proj>/<PS-NNN>/perf_test.py(解释器 settings.perf_evalscope_python)。
脚本落盘后可独立运行(任何装了 evalscope[perf] 的 python 均可),运行结束打印
`PERF_RESULT_JSON::{...}` 单行,平台解析该行回写 perf_runs.metrics。

指标映射(EvalScope 单位 s/ms → 平台 ms/百分数):
- latency 分位表 '50%'/'95%'/'99%'/'min'/'max' 行的 Latency(s) → p50_ms/p95_ms/p99_ms/min_ms/max_ms
- Avg TTFT (ms) → ttft_avg_ms;'95%' TTFT → ttft_p95_ms
- Output Throughput (tok/s) → tokens_per_sec_avg;Req Throughput (req/s) → rps
- failed/total*100 → error_rate(百分数,阈值 error_rate_max 同为百分数)
"""

from __future__ import annotations

import inspect
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

RESULT_PREFIX = "PERF_RESULT_JSON::"


def default_number(cfg: dict) -> int:
    """未指定 total_requests 时的请求总量默认值。

    evalscope 语义是「number 与 duration 谁先到谁停」。旧公式
    max(conc×30, duration×conc//8) 在高并发档位会先耗尽 number:
    实测 128 并发 / 180s 档位只跑了约 1/3 窗口就收工,p95 与错误率都不稳
    (2026-11-02 PS-013/026 扫荡档位即此问题)。因此固定 prompt 场景按
    conc×duration×3 给足余量, 让 **duration 成为唯一窗口边界**。

    随机档位例外: 每请求都要按 token 长度生成唯一 prompt(实测 ~150-200 条/s),
    number 既是供应上限也是生成成本, 不能无限放大, 沿用旧口径保底 conc×30。
    (2026-10-31 PFR-003 旧规则 conc×1000=14 万条, 预生成 40min 撞看门狗实案)
    """
    conc = int(cfg.get("concurrency") or 1)
    dur = int(cfg.get("duration_seconds") or 30)
    if cfg.get("tokenizer_path") and (cfg.get("min_prompt_length") or cfg.get("max_prompt_length")):
        return max(conc * 30, (dur * conc) // 8)
    return max(1000, conc * dur * 3)


def normalize_llm_endpoint(base_url: str) -> str:
    """用户常误把完整端点(…/chat/completions)作为 base_url 传入;若已以目标路径结尾,
    直接返回,否则补拼一次(2026-10-30 实案:PS-001 url 被拼成 /v1/chat/completions/chat/completions)。"""
    base = (base_url or "").rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def build_evalscope_payload(cfg: dict) -> dict:
    """由归一化后的场景 config 构造嵌入脚本的 EvalScope 参数包(只含脚本所需键)"""
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "url": normalize_llm_endpoint(cfg["base_url"]),
        "api_key": cfg.get("api_key") or "",
        "parallel": cfg["concurrency"],
        "number": cfg.get("total_requests") or default_number(cfg),
        "duration_seconds": cfg["duration_seconds"],
        "max_tokens": cfg["max_tokens"],
        "prompt": cfg.get("prompt") or "用三句话解释什么是性能测试",
        "read_timeout": cfg.get("timeout_seconds") or 300,
    }
    # 压测输入优先级: dataset_path(平台数据集导出) > 随机档位 > 固定 prompt
    if cfg.get("dataset_path"):
        payload["dataset_path"] = cfg["dataset_path"]
    elif cfg.get("tokenizer_path") and (cfg.get("min_prompt_length") or cfg.get("max_prompt_length")):
        # 随机档位模式(防 vLLM 前缀缓存污染基线):需 tokenizer 按长度生成乱码 prompt
        payload["tokenizer_path"] = cfg["tokenizer_path"]
        payload["min_prompt_length"] = int(cfg.get("min_prompt_length") or 128)
        payload["max_prompt_length"] = int(cfg.get("max_prompt_length") or 1024)
    return payload


def evaluate_thresholds(payload: dict, thresholds: dict) -> list[str]:
    """从原始指标推演阈值原因，同时供远端脚本和后端证据校验使用。"""
    lat = {row.get("Percentiles"): row.get("Latency (s)")
           for row in payload.get("percentiles") or [] if isinstance(row, dict)}
    metrics = payload.get("metrics") or {}
    total = metrics.get("Total Requests") or 0
    failed = metrics.get("Failed Requests") or 0
    error_rate = round(failed * 100 / total, 2) if total else 0.0
    checks = [
        ("p95_ms_max", (lat.get("95%") or 0) * 1000, "P95 时延 {m}ms > 阈值 {t}ms", True),
        ("error_rate_max", error_rate, "错误率 {m}% > 阈值 {t}%", True),
        ("rps_min", metrics.get("Req Throughput (req/s)"), "吞吐 {m} req/s < 阈值 {t}", False),
        ("ttft_ms_max", metrics.get("Avg TTFT (ms)"), "平均 TTFT {m}ms > 阈值 {t}ms", True),
        ("tokens_per_sec_min", metrics.get("Output Throughput (tok/s)"), "输出吞吐 {m} tok/s < 阈值 {t}", False),
    ]
    failed_reasons = []
    for key, value, fmt, fail_when_greater in checks:
        threshold = thresholds.get(key)
        if threshold in (None, "") or value is None:
            continue
        threshold = float(threshold)
        if (fail_when_greater and value > threshold) or (not fail_when_greater and value < threshold):
            failed_reasons.append(fmt.format(m=value, t=threshold))
    return failed_reasons


_LLM_SCRIPT_TEMPLATE = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""压测脚本(大模型): @@NAME@@ (@@IDENTIFIER@@)

由测试平台根据业务场景配置自动生成,基于 EvalScope 压测框架,可独立运行:
    pip install "evalscope[perf]>=1.13.0"   # 或用已装好 evalscope 的 python
    python perf_test.py

参数集中在下方 CONFIG/THRESHOLDS,按需调整后直接执行;
结果写入 ./outputs/<IDENTIFIER>/,控制台末行打印 PERF_RESULT_JSON::{metrics+percentiles}。
"""

import json
import os
import sys
import traceback

CONFIG = json.loads(@@CONFIG_JSON@@)
THRESHOLDS = json.loads(@@THRESHOLDS_JSON@@)
IDENTIFIER = "@@IDENTIFIER@@"

RESULT_PREFIX = "PERF_RESULT_JSON::"


@@THRESHOLD_FUNCTION@@


def main():
    from evalscope.perf.arguments import Arguments
    from evalscope.perf.main import run_perf_benchmark

    # evalscope 产物目录按 name+压测参数定位,重复执行会因 benchmark_data.db 已存在直接报错;
    # 默认不清理旧输出；平台上传的 UUID 目录本身已隔离。
    out_dir = os.path.abspath(os.environ.get("EVALSCOPE_OUTPUT_DIR", os.path.join(os.getcwd(), "outputs", IDENTIFIER)))

    random_mode = bool(CONFIG.get("tokenizer_path"))
    kwargs = dict(
        model=CONFIG["model"],
        url=CONFIG["url"],
        api="openai",
        api_key=CONFIG.get("api_key") or None,
        parallel=CONFIG["parallel"],
        number=CONFIG["number"],
        duration=CONFIG.get("duration_seconds"),
        max_tokens=CONFIG["max_tokens"],
        min_tokens=1,
        stream=True,
        read_timeout=CONFIG.get("read_timeout") or 300,
        connect_timeout=30,
        # evalscope 把 total_timeout 映射为 aiohttp 的 ClientTimeout(total=...),
        # 即**单请求全生命周期**上限(不是只作用于 connect_test, 见 http_client.py)。
        # 旧值固定 120s 会把正常排队的长请求截断成失败: 2026-11-02 PS-012 驻点 854 条
        # total_timeout 截断、把错误率抬到 3% 即此坑。这里按 max_tokens 反推上限
        # (保守按 5 tok/s 计, 下限 180s), 真正的"连接不通"由 connect_test 的 120s 预算兜住。
        total_timeout=max(180, int(CONFIG["max_tokens"]) / 5),
        num_workers=0,
        name=IDENTIFIER,
        outputs_dir=os.path.dirname(out_dir),
        no_timestamp=True,
    )
    input_mode = "dataset" if CONFIG.get("dataset_path") else ("random" if random_mode else "fixed-prompt")
    if CONFIG.get("dataset_path"):
        # 平台数据集导出的逐行 prompt(custom 数据集插件)
        kwargs.update(dataset="custom", dataset_path=CONFIG["dataset_path"])
    elif random_mode:
        # 随机乱码 prompt 按 token 长度生成,防服务端前缀缓存命中污染基线
        kwargs.update(
            dataset="random",
            tokenizer_path=CONFIG["tokenizer_path"],
            min_prompt_length=CONFIG.get("min_prompt_length") or 128,
            max_prompt_length=CONFIG.get("max_prompt_length") or 1024,
        )
    else:
        kwargs.update(dataset="line_by_line", prompt=CONFIG["prompt"])

    print(f"[evalscope] model={CONFIG['model']} parallel={CONFIG['parallel']} "
          f"number={CONFIG['number']} duration={CONFIG.get('duration_seconds')}s "
          f"mode={input_mode}", flush=True)

    try:
        results = run_perf_benchmark(Arguments(**kwargs))
    except Exception:
        traceback.print_exc()
        print(RESULT_PREFIX + json.dumps({"error": traceback.format_exc(limit=1)}, ensure_ascii=False), flush=True)
        sys.exit(1)

    def _ser(obj):
        if obj is None or isinstance(obj, (dict, list)):
            return obj
        if isinstance(obj, (str, int, float, bool)):
            return obj
        if hasattr(obj, "to_dict"):
            return obj.to_dict()
        if hasattr(obj, "model_dump"):
            return obj.model_dump(by_alias=True)
        try:
            return dict(obj)
        except (TypeError, ValueError):
            return vars(obj) if hasattr(obj, "__dict__") else str(obj)

    run = next(iter((results or {}).values()), {})
    pct = run.get("percentiles")
    rows = getattr(pct, "rows", None)
    if rows is None:
        rows = pct if isinstance(pct, list) else []
    payload = {
        "metrics": _ser(run.get("metrics")) or {},
        "percentiles": [_ser(r) for r in rows],
    }
    print(RESULT_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)

    failed_reasons = evaluate_thresholds(payload, THRESHOLDS)
    if failed_reasons:
        print("阈值未达标:")
        for reason in failed_reasons:
            print(f"  - {reason}")
        # 正常分支交付最终完整结果；失败原因另走独立日志，避免重复结果协议。
        sys.exit(2)
    print("阈值判定: 全部通过" if THRESHOLDS else "未配置阈值")



if __name__ == "__main__":
    main()
'''


def render_llm_script(scenario_identifier: str, scenario_name: str, cfg: dict, thresholds: dict) -> str:
    """渲染 EvalScope 驱动脚本源码;cfg 为 normalize_config 后的完整配置"""
    payload = build_evalscope_payload(cfg)
    config_literal = json.dumps(json.dumps(payload, ensure_ascii=False, indent=2))
    thresholds_literal = json.dumps(json.dumps(thresholds or {}, ensure_ascii=False, indent=2))
    return (
        _LLM_SCRIPT_TEMPLATE
        .replace("@@NAME@@", scenario_name)
        .replace("@@IDENTIFIER@@", scenario_identifier)
        .replace("@@CONFIG_JSON@@", config_literal)
        .replace("@@THRESHOLDS_JSON@@", thresholds_literal)
        .replace("@@THRESHOLD_FUNCTION@@", inspect.getsource(evaluate_thresholds))
    )


def _pct_row(percentiles: list[dict], label: str) -> dict:
    for row in percentiles or []:
        if row.get("Percentiles") == label:
            return row
    return {}


def _ms_s(val) -> float | None:
    return round(float(val) * 1000, 1) if val is not None else None


def map_evalscope_result(payload: dict) -> dict[str, Any]:
    """PERF_RESULT_JSON 负载 → 平台 perf_runs.metrics 结构"""
    m = payload.get("metrics") or {}
    pct = payload.get("percentiles") or []
    total = int(m.get("Total Requests") or 0)
    ok_n = int(m.get("Success Requests") or 0)
    failed_n = int(m.get("Failed Requests") or 0)
    row_min, row_max = _pct_row(pct, "min"), _pct_row(pct, "max")
    row_50, row_90, row_95, row_99 = (
        _pct_row(pct, "50%"), _pct_row(pct, "90%"), _pct_row(pct, "95%"), _pct_row(pct, "99%"),
    )

    metrics: dict[str, Any] = {
        "total_requests": total,
        "success": ok_n,
        "failed": failed_n,
        "error_rate": round(failed_n * 100 / total, 2) if total else 0.0,
        "rps": m.get("Req Throughput (req/s)"),
        "avg_ms": _ms_s(m.get("Avg Latency (s)")),
        "min_ms": _ms_s(row_min.get("Latency (s)")),
        "p50_ms": _ms_s(row_50.get("Latency (s)")),
        "p95_ms": _ms_s(row_95.get("Latency (s)")),
        "p99_ms": _ms_s(row_99.get("Latency (s)")),
        "max_ms": _ms_s(row_max.get("Latency (s)")),
        "errors_by_type": {},
        "sampled": False,
        "ttft_avg_ms": m.get("Avg TTFT (ms)"),
        "ttft_p95_ms": row_95.get("TTFT (ms)"),
        "ttft_p90_ms": row_90.get("TTFT (ms)"),
        "ttft_p99_ms": row_99.get("TTFT (ms)"),
        "tokens_per_sec_avg": m.get("Output Throughput (tok/s)"),
        # EvalScope 特色指标,保留在详情里展示
        "tpot_avg_ms": m.get("Avg TPOT (ms)"),
        "itl_avg_ms": m.get("Avg ITL (ms)"),
        "total_throughput_tok_s": m.get("Total Throughput (tok/s)"),
        "kv_cache_hit_rate_pct": m.get("KV Cache Hit Rate (%)"),
        # token 消耗细分(2026-11-02:成本核算)
        # EvalScope 直接给 Avg Input/Output Tokens,乘以总请求数得总量
        "input_tokens_total": round((m.get("Avg Input Tokens") or 0) * total),
        "output_tokens_total": round((m.get("Avg Output Tokens") or 0) * total),
        "completion_tokens_total": round((m.get("Avg Output Tokens") or 0) * total),  # 兼容旧字段
        # EvalScope 不直接暴露 prompt cache 命中 token 数;KV Cache Hit Rate 是推理层复用率,
        # 与 OpenAI usage.prompt_tokens_details.cached_tokens 口径不同,不混用。
        # 若未来 EvalScope 版本增加该字段,在此映射即可。
        "cached_tokens_total": 0,
        "engine": "evalscope",
    }
    fail = failed_n > 0
    if fail and ok_n == 0:
        metrics["errors_by_type"] = {"request_failed": failed_n}
    return metrics
