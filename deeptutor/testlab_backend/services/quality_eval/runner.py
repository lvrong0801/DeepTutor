"""质量评测执行器（主进程 / 评测服务可调）。

两种用法：
1. 直接 Python 调用 ``run_quality_eval(cases, req, settings)`` —— 主进程内嵌跑，
   前提是 settings.quality_eval_deps_path 已经注入 sys.path（由 ensure_quality_eval_deps
   完成，模块 import 时自动尝试）。
2. 被 API/agent 调用时，它返回 QualityEvalResult，由调用方决定要不要
   再拿去告警/写库/出报告。
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from .judge import build_judge_model
from .schemas import (
    CaseResult,
    GoldenCase,
    MetricScore,
    QualityEvalRequest,
    QualityEvalResult,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 隔离依赖注入
# ---------------------------------------------------------------------------

def ensure_quality_eval_deps(settings) -> bool:
    """把 settings.quality_eval_deps_path 写入 sys.path（幂等）。

    供各处调用方（服务启动 / runner 入口 / pytest conftest）统一使用；
    目录不存在时返回 False，由调用方决定是否抛错。
    """
    deps = Path(settings.quality_eval_deps_path)
    if not deps.is_absolute():
        # runner 位于 deeptutor/testlab_backend/services/quality_eval/runner.py
        # DeepTutor 仓库根 = parents[4]（deeptutor 之上）
        repo_root = Path(__file__).resolve().parents[4]
        deps = repo_root / deps
    deps = deps.resolve()
    if not deps.exists():
        logger.warning("DeepEval 隔离依赖目录不存在：%s", deps)
        return False
    s = str(deps)
    if s not in sys.path:
        sys.path.insert(0, s)
    return True


# ---------------------------------------------------------------------------
# 指标构造
# ---------------------------------------------------------------------------

def _build_metric(
    name: str,
    *,
    settings,
    judge_model,
    threshold: float,
    strict: bool,
    geval_criteria: Optional[str],
    geval_name: str,
):
    ensure_quality_eval_deps(settings)

    # 延迟 import：deps 注入后才可触达 deepeval
    from deepeval.metrics import (  # type: ignore
        AnswerRelevancyMetric,
        BiasMetric,
        ContextualPrecisionMetric,
        ContextualRecallMetric,
        ContextualRelevancyMetric,
        FaithfulnessMetric,
        GEval,
        HallucinationMetric,
        ToxicityMetric,
        SummarizationMetric,
    )
    from deepeval.test_case import LLMTestCaseParams as _Params  # type: ignore

    common: dict[str, Any] = {
        "model": judge_model,
        "threshold": threshold,
        "strict_mode": strict,
        "async_mode": True,
    }

    if name == "GEval":
        if not geval_criteria:
            raise ValueError("metrics 含 GEval 时必须提供 geval_criteria")
        return GEval(
            name=geval_name or "CustomCriteria",
            criteria=geval_criteria,
            evaluation_params=[_Params.INPUT, _Params.ACTUAL_OUTPUT],
            **common,
        )

    if name == "DAG":
        # 默认预设 DAG：空输出直接判 0 分（省钱且确定），非空调用 GEval 主评分
        if not geval_criteria:
            raise ValueError("metrics 含 DAG 时必须提供 geval_criteria（传给 GEval 主评分节点）")
        from deepeval.metrics.dag import DeepAcyclicGraph  # type: ignore
        from deepeval.metrics.dag.dag import DAGMetric  # type: ignore
        from deepeval.metrics.dag.nodes import BinaryJudgementNode  # type: ignore

        root = BinaryJudgementNode(
            criteria="actual_output 是否为非空且有意义的回答（不是空白/错误堆栈/I don't know 等无效输出）",
            evaluation_params=[_Params.ACTUAL_OUTPUT],
        )
        # 空/无效：直接 0 分
        root.add_verdict(verdict=False, score=0)
        # 非空：进 GEval 主评分（0..1）
        from deepeval.metrics import GEval as _GEval  # type: ignore
        sub_geval = _GEval(
            name=f"{geval_name or 'CustomCriteria'}_Inner",
            criteria=geval_criteria,
            evaluation_params=[_Params.INPUT, _Params.ACTUAL_OUTPUT],
            threshold=threshold,
            strict_mode=strict,
            model=judge_model,
            async_mode=True,
        )
        root.add_verdict(verdict=True, then=sub_geval)

        dag = DeepAcyclicGraph(root_nodes=[root])
        return DAGMetric(
            name=f"DAG_{geval_name or 'Custom'}",
            dag=dag,
            threshold=threshold,
            model=judge_model,
            async_mode=True,
            strict_mode=strict,
        )

    table = {
        "Faithfulness": FaithfulnessMetric,
        "AnswerRelevancy": AnswerRelevancyMetric,
        "ContextualPrecision": ContextualPrecisionMetric,
        "ContextualRecall": ContextualRecallMetric,
        "ContextualRelevancy": ContextualRelevancyMetric,
        "Hallucination": HallucinationMetric,
        "Bias": BiasMetric,
        "Toxicity": ToxicityMetric,
        "Summarization": SummarizationMetric,
    }
    cls = table.get(name)
    if cls is None:
        raise ValueError(f"不支持的指标: {name}")
    return cls(include_reason=True, **common)


def _to_test_case(case: GoldenCase):
    from deepeval.test_case import LLMTestCase  # type: ignore

    return LLMTestCase(
        input=case.input,
        actual_output=case.actual_output or "",
        expected_output=case.expected_output,
        retrieval_context=case.retrieval_context,
        context=case.context,
        additional_metadata=case.additional_metadata,
    )


async def _fill_actual_outputs(
    cases: list[GoldenCase],
    req: QualityEvalRequest,
    settings,
) -> None:
    """对 actual_output 为空的 case，调被测模型走 new-api 网关产出（就地修改 cases）。

    这个回填把 quality_eval 从"只能评黄金集"扩展到"现场出题现场测"：
    - req.model 配置 = 被测模型名（new-api 大小写敏感）
    - call_api_base/call_api_key 缺省时回落主 llm_*（同 judge 同网关）
    - 产出失败就写入空串，让后续 faithfulness 等指标按空输出正常打分（通常低分，
      能体现上游模型故障，而不是把整条 run 挂掉）。
    """
    from .judge import NewApiJudgeModel  # judge 复用同网关同步 client

    to_fill = [c for c in cases if not (c.actual_output and c.actual_output.strip())]
    if not to_fill:
        return

    api_base = req.call_api_base or settings.llm_api_base
    api_key = req.call_api_key or settings.llm_api_key
    model = req.model or settings.llm_model
    if not (api_base and api_key and model):
        raise RuntimeError(
            f"{len(to_fill)} 条 case 缺 actual_output，但被测模型配置不完整："
            f"req.model={req.model!r} + call_api_base/call_api_key 未配置时"
            f"需要 settings.llm_api_base/llm_api_key/llm_model 已配（new-api 网关）。"
        )

    producer = NewApiJudgeModel(
        model=model,
        api_base=api_base,
        api_key=api_key,
        temperature=req.call_temperature,
    )
    logger.info("actual_output 回填：%d/%d case 使用被测模型 %s", len(to_fill), len(cases), model)

    async def _one(c: GoldenCase) -> None:
        prompt = c.input if not req.system_prompt else f"{req.system_prompt}\n\n{c.input}"
        try:
            c.actual_output = await producer.a_generate(prompt, schema=None)
        except Exception as e:  # noqa: BLE001
            logger.warning("actual_output 回填失败 (input=%.40s): %s", c.input, e)
            c.actual_output = ""

    import asyncio

    await asyncio.gather(*(_one(c) for c in to_fill))


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

async def run_quality_eval(
    cases: Iterable[GoldenCase],
    req: QualityEvalRequest,
    settings,
) -> QualityEvalResult:
    """跑一批 case 的质量评测，返回聚合结果（并视配置回写 MLflow）。"""
    started = time.perf_counter()

    if not ensure_quality_eval_deps(settings):
        raise RuntimeError(
            "DeepEval 隔离依赖缺失：请先执行 scripts/setup_quality_eval.py 安装"
        )

    # threshold/strict 回落 settings
    threshold = req.threshold if req.threshold is not None else settings.quality_eval_threshold
    strict = req.strict if req.strict is not None else settings.quality_eval_strict
    experiment = (
        req.mlflow_experiment
        or getattr(settings, "quality_eval_mlflow_experiment", "quality-eval")
    )
    run_name = req.run_name or f"eval-{int(time.time())}"

    judge = build_judge_model(settings)
    cases = list(cases)

    # actual_output 缺省时先调被测模型产出（喂给 deepeval 评分）
    await _fill_actual_outputs(cases, req, settings)

    metrics = [
        _build_metric(
            m,
            settings=settings,
            judge_model=judge,
            threshold=threshold,
            strict=strict,
            geval_criteria=req.geval_criteria,
            geval_name=req.geval_name,
        )
        for m in req.metrics
    ]

    # ----------- 评测循环（单 case 多指标，DeepEval a_measure 内已异步并发） -----------
    case_results: list[CaseResult] = []
    metric_buckets: dict[str, list[float]] = {m: [] for m in req.metrics}
    metric_pass: dict[str, int] = {m: 0 for m in req.metrics}
    total_cost_usd = 0.0

    from deepeval.evaluate.execute import a_execute_test_cases  # type: ignore
    from deepeval.evaluate.configs import AsyncConfig, CacheConfig, DisplayConfig, ErrorConfig  # type: ignore

    test_cases = [_to_test_case(c) for c in cases]

    async_cfg = AsyncConfig(
        run_async=True,
        max_concurrent=settings.quality_eval_max_concurrency,
        throttle_value=0,
    )
    test_results = await a_execute_test_cases(
        test_cases,
        metrics,
        async_config=async_cfg,
        error_config=ErrorConfig(ignore_errors=True),
        cache_config=CacheConfig(write_cache=False),
        # 沙箱 Windows 终端 GBK + rich ✨ 崩溃问题，关掉动画和结果回显
        display_config=DisplayConfig(
            show_indicator=False,
            print_results=False,
            verbose_mode=False,
            inspect_after_run=False,
        ),
    )

    for i, res in enumerate(test_results):
        one = CaseResult(
            input=res.input if hasattr(res, "input") else cases[i].input,
            actual_output=getattr(res, "actual_output", cases[i].actual_output) or cases[i].actual_output,
        )
        case_pass = True
        for mres in getattr(res, "metrics_data", []) or []:
            name = mres.name
            score = float(mres.score or 0.0)
            thr = float(getattr(mres, "threshold", threshold) or threshold)
            passed = bool(getattr(mres, "success", score >= thr))
            latency_ms = getattr(mres, "evaluation_latency", None)
            cost_usd = getattr(mres, "evaluation_cost", None)
            if cost_usd:
                total_cost_usd += float(cost_usd)

            one.metrics.append(
                MetricScore(
                    metric=name,
                    score=score,
                    threshold=thr,
                    passed=passed,
                    reason=getattr(mres, "reason", None),
                    evaluation_cost=cost_usd,
                    evaluation_latency_ms=latency_ms,
                )
            )
            base_name = name.split(" (")[0]  # GEval 可能带 (name) 后缀
            if base_name in metric_buckets:
                metric_buckets[base_name].append(score)
                metric_pass[base_name] += 1 if passed else 0
            if not passed:
                case_pass = False
        one.overall_passed = case_pass
        if not case_pass:
            one.error = "one or more metrics below threshold"
        case_results.append(one)

    # ----------- 汇总 -----------
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    total = len(case_results)
    passed = sum(1 for c in case_results if c.overall_passed)

    summary: dict[str, dict[str, float]] = {}
    for m_name, scores in metric_buckets.items():
        if not scores:
            continue
        n = len(scores)
        summary[m_name] = {
            "avg": sum(scores) / n,
            "min": min(scores),
            "max": max(scores),
            "n": float(n),
            "pass_rate": metric_pass[m_name] / n if n else 0.0,
        }

    result = QualityEvalResult(
        experiment=experiment,
        run_name=run_name,
        total_cases=total,
        passed_cases=passed,
        pass_rate=(passed / total) if total else 0.0,
        metric_summary=summary,
        total_eval_cost_usd=round(total_cost_usd, 6),
        judge_model=getattr(judge, "_model_name", None),
        duration_ms=round(elapsed_ms, 2),
        cases=case_results,
    )

    if req.log_to_mlflow and getattr(settings, "quality_eval_mlflow_enabled", True):
        from . import mlflow_logger

        mlflow_logger.log_result(
            result,
            tag_source="quality_eval.runner",
            mlflow_run_id=req.mlflow_run_id,  # 同 run 同框：resume 既有 perf run
        )

    return result
