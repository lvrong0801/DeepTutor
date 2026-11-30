"""质量评测的数据契约。

三种入口统一收敛到这两组 model：
- HTTP API（FastAPI 路由 body）
- Python 调用（testlab_backend 内部 agent/service）
- CI pytest（tests/ 下 assert_test 之间传递）
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


MetricName = Literal[
    # RAG 五件套
    "Faithfulness",
    "AnswerRelevancy",
    "ContextualPrecision",
    "ContextualRecall",
    "ContextualRelevancy",
    # 通用质量
    "Hallucination",
    "Bias",
    "Toxicity",
    "Summarization",
    # 自定义
    "GEval",
    # 确定性 presets（见 runner._build_metric）
    "DAG",          # 空输出预检 + GEval 主评（默认省钱确定性 DAG）
]


class GoldenCase(BaseModel):
    """一条评测样本（对应 DeepEval 的 LLMTestCase / Golden）。"""

    input: str
    actual_output: Optional[str] = None       # 为空时 runner 会先调被测模型产出
    expected_output: Optional[str] = None
    retrieval_context: Optional[list[str]] = None  # RAG 场景必给
    context: Optional[list[str]] = None            # Hallucination 等用
    additional_metadata: dict[str, Any] = Field(default_factory=dict)


class QualityEvalRequest(BaseModel):
    """一次质量评测请求。"""

    model: Optional[str] = None                # 被测模型；空 → 不主动调（actual_output 必填）
    metrics: list[MetricName] = Field(default_factory=lambda: ["Faithfulness"])
    threshold: Optional[float] = None          # 覆盖 settings.quality_eval_threshold
    strict: Optional[bool] = None              # 覆盖 settings.quality_eval_strict
    geval_criteria: Optional[str] = None       # metrics 含 GEval 或 DAG 时必填
    geval_name: str = "CustomCriteria"

    # 被测模型调用参数（actual_output 为空时生效）
    call_api_base: Optional[str] = None
    call_api_key: Optional[str] = None
    call_temperature: float = 0.3
    system_prompt: Optional[str] = None

    # MLflow 回写
    run_name: Optional[str] = None
    mlflow_experiment: Optional[str] = None    # 覆盖 quality_eval_mlflow_experiment
    mlflow_run_id: Optional[str] = None        # ❗同 run 同框：传入既有 run_id 时 resume 写入该 run
    log_to_mlflow: bool = True
    extra_mlflow_tags: dict[str, str] = Field(default_factory=dict)


class MetricScore(BaseModel):
    metric: str
    score: float
    threshold: float
    passed: bool
    reason: Optional[str] = None
    evaluation_cost: Optional[float] = None    # USD（judge token 折算）
    evaluation_latency_ms: Optional[float] = None


class CaseResult(BaseModel):
    input: str
    actual_output: Optional[str] = None
    metrics: list[MetricScore] = Field(default_factory=list)
    overall_passed: bool = True
    error: Optional[str] = None


class QualityEvalResult(BaseModel):
    """runner 产出的最小完整结果集（回写 MLflow / 出报告共用）。"""

    experiment: str
    run_name: str
    mlflow_run_id: Optional[str] = None
    mlflow_tracking_uri: Optional[str] = None

    total_cases: int = 0
    passed_cases: int = 0
    pass_rate: float = 0.0

    # 聚合分：metric -> {avg, min, max, n}
    metric_summary: dict[str, dict[str, float]] = Field(default_factory=dict)
    total_eval_cost_usd: float = 0.0
    judge_model: Optional[str] = None
    duration_ms: float = 0.0

    cases: list[CaseResult] = Field(default_factory=list)
