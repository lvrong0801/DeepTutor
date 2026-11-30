"""轻量 MLflow 回写器：评测结果以 run 形式落到 8100 评测平台。

约束：
- tracking URI / 鉴权 / 实验名解析全部沿用 agents/base.setup_mlflow_tracing 的
  环境变量约定（MLFLOW_TRACKING_URI / MLFLOW_TRACKING_TOKEN / WEB_AGENT_MLFLOW_TRACING）
- 8100 TCP 2 秒速败探测：评测平台没起时静默跳过，绝不拖住 CI 或服务
- 一次质量评测 = 一个 run；每条 case 一个 step 的指标曲线；总览指标 step=None
- 与 tracing 侧完全隔离：独立实验名（默认 quality-eval），不碰 langchain autolog
"""

from __future__ import annotations

import logging
import os
import socket
from typing import Optional

from deepeval.test_case import LLMTestCase  # type: ignore

from .schemas import QualityEvalResult

logger = logging.getLogger(__name__)


_MLFLOW_DEFAULT_URI = "http://127.0.0.1:8100/mlflow"


def _resolve_tracking_uri() -> str:
    return os.getenv("MLFLOW_TRACKING_URI", _MLFLOW_DEFAULT_URI)


def _tcp_probe(uri: str, timeout: float = 2.0) -> bool:
    from urllib.parse import urlparse

    parts = urlparse(uri)
    try:
        with socket.create_connection((parts.hostname, parts.port or 80), timeout=timeout):
            return True
    except OSError:
        return False


def is_available() -> bool:
    """评测平台可达性预检：tracing 关停开关 + TCP 端口速败。"""
    if os.getenv("WEB_AGENT_MLFLOW_TRACING", "1") == "0":
        return False
    return _tcp_probe(_resolve_tracking_uri())


def log_result(
    result: QualityEvalResult,
    *,
    tag_source: str = "deepeval",
    mlflow_run_id: Optional[str] = None,
) -> Optional[str]:
    """把评测结果回写 MLflow。返回 run_id；平台不可达时返回 None（已 warning）。

    指标命名约定：
    - 总览： quality.pass_rate / quality.avg_score.<metric> / quality.total_cost_usd / quality.duration_ms
    - 单 case 曲线： score.<metric>  （step=case_index）
    - 标签： qualityeval=true, source=deepeval, judge_model, model_under_test
    - artifact： result.json 全量结果

    同 run 同框：传 mlflow_run_id 则 resume 进既有 run（perf_evalscope 已写了性能分的
    run，质量分追加到同一 run 实现"一份数据两视角"）；否则按 result.experiment/run_name
    新开一个 run。resume 时不另设 experiment、不改 run_name，避免覆盖原 run 上下文。
    """
    uri = _resolve_tracking_uri()
    if not is_available():
        logger.warning("MLflow 评测平台不可达（uri=%s），跳过回写", uri)
        return None

    try:
        import mlflow  # 评测链路不要求主进程装，走子进程；主进程有 mlflow 时也无需 autolog
    except Exception as e:  # noqa: BLE001
        logger.warning("mlflow 客户端未安装，跳过回写: %s", e)
        return None

    try:
        mlflow.set_tracking_uri(uri)

        if mlflow_run_id:
            # resume 既有 run —— 不再 set_experiment（属于既有 run 的 experiment），
            # 避免人为把质量分写错实验
            run_ctx = mlflow.start_run(run_id=mlflow_run_id)
            logger.info("MLflow resume run_id=%s（同一 run 同框写入质量分）", mlflow_run_id)
        else:
            mlflow.set_experiment(result.experiment)
            run_ctx = mlflow.start_run(run_name=result.run_name)

        with run_ctx as run:
            result.mlflow_run_id = run.info.run_id

            mlflow.set_tags({
                "qualityeval": "true",
                "source": tag_source,
                **({"judge_model": result.judge_model} if result.judge_model else {}),
            })

            # 总览指标
            mlflow.log_metric("quality.pass_rate", result.pass_rate)
            mlflow.log_metric("quality.total_eval_cost_usd", result.total_eval_cost_usd)
            mlflow.log_metric("quality.duration_ms", result.duration_ms)
            for m_name, agg in result.metric_summary.items():
                mlflow.log_metrics(
                    {
                        f"quality.avg_score.{m_name}": agg["avg"],
                        f"quality.min_score.{m_name}": agg["min"],
                        f"quality.max_score.{m_name}": agg["max"],
                        f"quality.pass_rate.{m_name}": agg.get("pass_rate", 0.0),
                    }
                )

            # 单 case 曲线（按 case 顺序 step）
            for idx, case in enumerate(result.cases):
                per_case_metrics = {
                    f"case.{idx}.score.{ms.metric}": ms.score for ms in case.metrics
                }
                if per_case_metrics:
                    mlflow.log_metrics(per_case_metrics, step=idx)

            # 全量结果 JSON artifact
            try:
                import json
                import tempfile

                with tempfile.TemporaryDirectory() as td:
                    path = os.path.join(td, "quality_eval_result.json")
                    with open(path, "w", encoding="utf-8") as fh:
                        json.dump(result.model_dump(mode="json"), fh, ensure_ascii=False, indent=2)
                    mlflow.log_artifact(path, artifact_path="quality_eval")
            except Exception as e:  # noqa: BLE001
                logger.warning("quality_eval artifact 落盘失败（run 指标已写）: %s", e)

        result.mlflow_tracking_uri = uri
        logger.info(
            "MLflow 回写完成: exp=%s run=%s id=%s cases=%d%s",
            result.experiment, result.run_name, result.mlflow_run_id, result.total_cases,
            "（resume 进既有 run）" if mlflow_run_id else "",
        )
        return result.mlflow_run_id
    except Exception as e:  # noqa: BLE001
        logger.warning("MLflow 回写失败: %s", e)
        return None
