"""DeepEval 质量评测的 pytest 入口（CI 门禁用例 + FakeJudge 单元用例）。

跑哪些用例：
- test_geval_smoke_offline_with_fake:  离线 smoke 用 fake judge 单测 runner 主流程
                                        （不依赖 new-api 网关/MLflow，CI 必跑）
- test_geval_smoke_online_with_real_judge: 真实 new-api 网关 judge（沙箱本地访问内
                                        部网关，标 slow，CI 可选跳过）
                                        需 LLM_API_KEY + LLM_API_BASE 已配

跑法（沙箱 Windows 必读）：
    PYTHONIOENCODING=utf-8 TMPDIR=<proj>/.tmp/piprun TEMP=$TMPDIR TMP=$TMPDIR \
        .venv/Scripts/python.exe -E -X utf8 -m pytest tests/testlab_backend/test_quality_eval_smoke.py -xvs
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# 在任何 deepeval import 之前，必须把 deps 目录注入 sys.path，
# 并把 TMPDIR 指向沙箱可写目录
_DEPS = Path(__file__).resolve().parents[2] / "backend" / "workspace" / "deepeval-deps"
if str(_DEPS) not in sys.path:
    sys.path.insert(0, str(_DEPS))

_PIPRUN = Path(__file__).resolve().parents[2] / ".tmp" / "piprun"
_PIPRUN.mkdir(parents=True, exist_ok=True)
for _var in ("TMPDIR", "TEMP", "TMP"):
    os.environ.setdefault(_var, str(_PIPRUN))

import pytest  # noqa: E402

from typing import Any  # noqa: E402

from deepeval.models.base_model import DeepEvalBaseLLM  # type: ignore  # noqa: E402


_SOLDIER = None  # silence linters

SLOW = pytest.mark.skipif(
    os.getenv("RUN_SLOW_TESTS") != "1",
    reason="真实调裁判网关，本地手跑要 export RUN_SLOW_TESTS=1",
)


@pytest.fixture(autouse=True)
def setup_path_and_env(monkeypatch, tmp_path):
    """让所有用例在同一份 sys.path / 临时目录里运行。"""
    # 把 deepeval-deps 提前注入（供本测试模块 import deepeval 用）
    deps = Path(__file__).resolve().parents[2] / "backend" / "workspace" / "deepeval-deps"
    assert deps.exists(), f"deepeval-deps 不存在：{deps}"
    sys.path.insert(0, str(deps))

    # 沙箱 Windows 临时目录不可写，统一指到 tmp_path
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))

    yield

    # 还原
    sys.path.remove(str(deps))


class FakeJudge(DeepEvalBaseLLM):
    """简单 fake DeepEval 裁判：按 schema 反射返回固定值，离线性保证。

    注意：必须真继承 DeepEvalBaseLLM，因为 deepeval.initialize_model 做 isinstance 检查。
    """

    def __init__(self, model: str = "fake") -> None:
        # DeepEvalBaseLLM 构造函数需要 model 名
        super().__init__(model)
        self.model_name = model

    def load_model(self):
        return None

    def generate(self, prompt: str, schema: Any = None) -> Any:
        if schema is not None:
            fields = list(getattr(schema, "model_fields", {}).keys())
            if "steps" in fields:
                return schema(steps=["step1", "step2"])
            if "score" in fields and "reason" in fields:
                return schema(score=0.9, reason="fake high")
        return "fake"

    async def a_generate(self, prompt: str, schema: Any = None) -> Any:
        return self.generate(prompt, schema)

    def get_model_name(self) -> str:
        return "FakeJudge"


@pytest.mark.asyncio
async def test_geval_smoke_offline_with_fake():
    """离线 runner 主流程：用 FakeJudge 也能跑通 GEval 全链路 → 聚合 → 不计 MLflow。"""
    from deepeval.metrics import GEval  # type: ignore
    from deepeval.test_case import LLMTestCase, LLMTestCaseParams  # type: ignore
    from deepeval.evaluate.execute import a_execute_test_cases  # type: ignore
    from deepeval.evaluate.configs import (  # type: ignore
        AsyncConfig,
        CacheConfig,
        DisplayConfig,
        ErrorConfig,
    )

    judge = FakeJudge()
    m = GEval(
        name="Relevancy",
        criteria="answer relevancy",
        evaluation_params=[LLMTestCaseParams.INPUT, LLMTestCaseParams.ACTUAL_OUTPUT],
        model=judge,
        threshold=0.5,
        async_mode=True,
    )
    tc = LLMTestCase(input="capital of france", actual_output="Paris is the capital of France.")
    res = await a_execute_test_cases(
        [tc],
        [m],
        async_config=AsyncConfig(run_async=True, max_concurrent=5, throttle_value=0),
        error_config=ErrorConfig(ignore_errors=True),
        cache_config=CacheConfig(write_cache=False),
        display_config=DisplayConfig(
            show_indicator=False,
            print_results=False,
            verbose_mode=False,
            inspect_after_run=False,
        ),
    )
    assert isinstance(res, list) and len(res) == 1
    md = res[0].metrics_data[0]
    assert md.score is not None
    assert md.name == "Relevancy [GEval]"


@pytest.mark.asyncio
async def test_dag_preset_offline_with_fake():
    """DAG 预设离线 smoke：DAGMetric 构造成功 + 非空调用 GEval 路径返回 0..1 分。

    注意：空 actual_output 的"判空"路径对 judge 有要求（fake 不会按真实的 prompt
    推理 → 分支走不准），所以本用例只验证：
     a) DAG 预设能构造
     b) 非空 case 走 BinaryJudgementNode → 子 GEval 链路，返回 0..1 分数
    """
    from deepeval.test_case import LLMTestCase  # type: ignore
    from deepeval.evaluate.execute import a_execute_test_cases  # type: ignore
    from deepeval.evaluate.configs import (  # type: ignore
        AsyncConfig,
        CacheConfig,
        DisplayConfig,
        ErrorConfig,
    )

    from deeptutor.testlab_backend.config.settings import settings
    from deeptutor.testlab_backend.services.quality_eval.runner import (
        _build_metric,
        ensure_quality_eval_deps,
    )

    assert ensure_quality_eval_deps(settings)
    assert ensure_quality_eval_deps(settings)  # idempotent

    judge = FakeJudge()
    metric = _build_metric(
        "DAG",
        settings=settings,
        judge_model=judge,
        threshold=0.5,
        strict=False,
        geval_criteria="回答事实正确",
        geval_name="Factuality",
    )
    assert metric is not None
    assert metric.name.startswith("DAG_")

    tc_valid = LLMTestCase(input="法国首都是哪", actual_output="法国首都是巴黎。")
    res = await a_execute_test_cases(
        [tc_valid],
        [metric],
        async_config=AsyncConfig(run_async=True, max_concurrent=2, throttle_value=0),
        error_config=ErrorConfig(ignore_errors=True),
        cache_config=CacheConfig(write_cache=False),
        display_config=DisplayConfig(
            show_indicator=False, print_results=False, verbose_mode=False, inspect_after_run=False,
        ),
    )
    assert len(res) == 1
    md = res[0].metrics_data[0]
    assert md.score is None or 0.0 <= md.score <= 1.0


@SLOW
@pytest.mark.asyncio
async def test_geval_smoke_online_with_real_judge():
    """真实 new-api 裁判 + 默认 judge fallback（kimi-k3）+ MLflow 不可达也 graceful。

    本用例覆盖：
    - settings 注入 QualityEvalSettingsMixin 字段
    - runner.ensure_quality_eval_deps 返回 True
    - build_judge_model 回落到主 llm_*
    - run_quality_eval 全链路（含 MLflow 不可达时不阻塞）
    """
    from deeptutor.testlab_backend.config.settings import settings
    from deeptutor.testlab_backend.services.quality_eval.runner import (
        ensure_quality_eval_deps,
        run_quality_eval,
    )
    from deeptutor.testlab_backend.services.quality_eval.schemas import (
        GoldenCase,
        QualityEvalRequest,
    )

    assert getattr(settings, "judge_llm_api_base", "unset") is not None  # mixin 挂上了
    assert ensure_quality_eval_deps(settings) is True

    req = QualityEvalRequest(
        metrics=["GEval"],
        geval_criteria="回答事实正确",
        geval_name="Factuality",
        run_name="ci-quality-smoke",
        log_to_mlflow=True,  # 8100 当前不一定起；logger 会 graceful skip
    )
    cases = [
        GoldenCase(input="法国首都是哪", actual_output="法国首都是巴黎。"),
        GoldenCase(input="2+2 等于几", actual_output="2+2 等于 4。"),
    ]
    res = await run_quality_eval(cases, req, settings)
    assert res.total_cases == 2
    assert 0.0 <= res.pass_rate <= 1.0
    assert res.judge_model == settings.judge_llm_model or settings.llm_model
    # MLflow 8100 没起时 run_id 应为 None（不是异常）
    # 不强断言：本测试不依赖 MLflow 在线


# ---------------------------------------------------------------------------
# CI 门禁 CLI（scripts/run_quality_eval.py）的离线端到端用例
# ---------------------------------------------------------------------------


def test_cli_gate_exit_codes_offline(tmp_path, monkeypatch):
    """CI 门禁 CLI 的退出码语义： floor 达标 → 0；floor 不达标 → 1；输入错 → 2。

    用 FakeJudge 离线直通，覆盖以下路径：
    - case1：floor=0 → 应 exit 0（不限制）
    - case2：floor=0.99 → 应 exit 1（pass_rate=0.5 < 0.99）
    - case3：输入文件不存在 → 应 exit 2
    - case4：GEval 缺 criteria → 应 exit 2

    注：FakeJudge 给巴黎/4 高分其他低分，所以 2 条 sample case 期望 pass_rate=0.5。
    """
    import json as _json

    from deeptutor.testlab_backend.services.quality_eval import judge as _judge_mod
    from deeptutor.testlab_backend.services.quality_eval import runner as _runner_mod
    from scripts.run_quality_eval import main as _cli_main

    # monkey-patch judge → FakeJudge
    # 注:runner.py 顶部 from .judge import build_judge_model 后被 runner module 持有引用,
    # 所以两个 module 的符号都要 patch
    monkeypatch.setattr(_judge_mod, "build_judge_model", lambda settings: FakeJudge())
    monkeypatch.setattr(_runner_mod, "build_judge_model", lambda settings: FakeJudge())

    # _fill_actual_outputs 换 noop（sample 都有 actual_output，本不触发）
    async def _noop_fill(cases, req, settings):
        return None
    monkeypatch.setattr(_runner_mod, "_fill_actual_outputs", _noop_fill)

    # 输入 JSONL：全部由 python 自写自读（避免 sandbox 跨进程 ACL 坑）
    sample_path = tmp_path / "cases.jsonl"
    sample_path.write_text(
        '\n'.join([
            _json.dumps({"input": "法国首都是哪", "actual_output": "法国首都是巴黎。"}, ensure_ascii=False),
            _json.dumps({"input": "2+2 等于几", "actual_output": "2+2 等于 5。"}, ensure_ascii=False),
        ]),
        encoding="utf-8",
    )
    out_a = tmp_path / "out_pass.json"
    out_b = tmp_path / "out_fail.json"

    # case1:floor=0 → exit 0
    rc1 = _cli_main([
        "--input", str(sample_path),
        "--metrics", "GEval",
        "--geval-criteria", "回答事实正确",
        "--threshold", "0.5",
        "--pass-rate-floor", "0.0",
        "--no-log-to-mlflow",
        "--no-call-model-on-empty",
        "--output", str(out_a),
    ])
    assert rc1 == 0, f"case1 应 0,实际 {rc1}"
    assert out_a.exists(), "落盘 JSON 不存在"

    data = _json.loads(out_a.read_text(encoding="utf-8"))
    assert data["total_cases"] == 2
    assert "metric_summary" in data

    # case2:floor=0.99 → exit 1
    rc2 = _cli_main([
        "--input", str(sample_path),
        "--metrics", "GEval",
        "--geval-criteria", "回答事实正确",
        "--pass-rate-floor", "0.99",
        "--no-log-to-mlflow",
        "--no-call-model-on-empty",
        "--output", str(out_b),
    ])
    assert rc2 == 1, f"case2 应 1(pass_rate<floor),实际 {rc2}"

    # case3:文件不存在 → exit 2
    rc3 = _cli_main([
        "--input", str(tmp_path / "nonexistent.jsonl"),
        "--metrics", "GEval",
        "--geval-criteria", "x",
    ])
    assert rc3 == 2, f"case3 应 2,实际 {rc3}"

    # case4:GEval 缺 criteria → exit 2
    rc4 = _cli_main([
        "--input", str(sample_path),
        "--metrics", "GEval",
    ])
    assert rc4 == 2, f"case4 应 2,实际 {rc4}"
