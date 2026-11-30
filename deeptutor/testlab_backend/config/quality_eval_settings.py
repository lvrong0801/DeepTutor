"""质量评测配置项，追加进主 Settings。

为避免直接改主 settings.py 造成合并冲突面过大，本文件以 mixin 形式被主
Settings 继承；所有字段 env 前缀沿用全局约定（裸 key、大小写不敏感）。
"""

from pydantic_settings import BaseSettings


class QualityEvalSettingsMixin(BaseSettings):
    """DeepEval 质量评测专用配置。

    judge 裁判模型默认完全复用主 llm_*（new-api 网关 kimi/GLM），可单独覆盖。
    DeepEval 依赖路径与 evalscope-deps 同层、同注入模式。
    """

    # DeepEval 隔离依赖目录（与 evalscope-deps 同级，锚定仓库根）
    quality_eval_deps_path: str = "backend/workspace/deepeval-deps"

    # 裁判（judge）模型：默认空 → runner 里回落复用主 llm_* 配置
    judge_llm_api_base: str | None = None
    judge_llm_api_key: str | None = None
    judge_llm_model: str | None = None

    # 评测行为
    quality_eval_threshold: float = 0.5          # 指标默认及格线
    quality_eval_timeout_seconds: int = 300      # 批量评测总超时
    quality_eval_strict: bool = False            # strict_mode: 分数二值化降 flaky
    quality_eval_max_concurrency: int = 10       # 指标并发上限（压 judge 网关要克制）

    # MLflow 回写开关与实验名（URI/探测复用 agents/base 约定，不在此重复）
    quality_eval_mlflow_enabled: bool = True
    quality_eval_mlflow_experiment: str = "quality-eval"
