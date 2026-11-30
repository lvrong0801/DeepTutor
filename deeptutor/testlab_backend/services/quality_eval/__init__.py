"""质量评测模块：DeepEval 指标 + MLflow 回写 + new-api 裁判模型。

定位（与 perf_evalscope/MLflow 互补，见 2026-11-15 评测体系对比结论）：
- perf_evalscope  → 性能层（TTFT/TPS/成本），evalscope 子进程驱动
- quality_eval    → 质量层（Faithfulness/G-Eval/幻觉），DeepEval 库内嵌驱动
- MLflow          → 两边指标统一回写同一 run，trace 持久化归档

依赖隔离：DeepEval 及其依赖装在 backend/workspace/deepeval-deps 隔离目录，
运行时依 settings.quality_eval_deps_path 注入 sys.path，主 .venv 零污染
（与 evalscope-deps 同模式；本机 WDAC 策略禁止新建 venv 的不受影响）。
"""

__all__ = [
    "judge",
    "schemas",
    "mlflow_logger",
    "runner",
]
