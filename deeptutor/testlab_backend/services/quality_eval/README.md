# quality_eval — DeepEval 质量评测模块

把 **DeepEval 4.3.4** 的内嵌评测能力集成进 DeepTutor 测试平台，**与 MLflow 互补**：
质量分进 MLflow 同一实验，性能分由 perf_evalscope/evalscope 提供，两边一份数据两个视角。

## 架构（一句话）

**不替换 MLflow**：performance trace/实验对比/模型注册中心**仍用 MLflow**（既有资产不动）；
**只补"质量裁判"层**：Faithfulness / GEval / Contextual 三件套，分数以 MLflow metric 回写同 run 或独立实验。

```
压测层: evalscope  → 性能指标 (TTFT/TPS/成本)
                      ↓ 同 run 或相邻 run
质量层: quality_eval (本模块) → DeepEval 评分 (judge 走 new-api)
                      ↓ mlflow.log_metrics 回写
存储层: MLflow 8100 (评测平台)
```

## 依赖隔离

DeepEval 大依赖（mlflow/scipy/pandas/scikit-learn/pyarrow 等共 140 个）装在 `backend/workspace/deepeval-deps/`，由 `runner.ensure_quality_eval_deps(settings)` 在 **运行时**注入 `sys.path`，主 `.venv` 零污染。装依赖用：

```bash
uv pip install --python .venv/Scripts/python.exe --target backend/workspace/deepeval-deps mlflow deepeval
```

## 配置（pydantic Settings，env 直读 `.env`）

```env
# 裁判模型：留空则全部回落到主 LLM（new-api 网关 kimi-k3）
JUDGE_LLM_API_BASE=http://10.99.134.35:50200/v1
JUDGE_LLM_API_KEY=sk-...
JUDGE_LLM_MODEL=GLM-5.3     # 大小写敏感

QUALITY_EVAL_THRESHOLD=0.5
QUALITY_EVAL_STRICT=false           # true 时分数二值化降 flaky
QUALITY_EVAL_MAX_CONCURRENCY=10    # 同时压 judge 的并发上限
QUALITY_EVAL_TIMEOUT_SECONDS=300
QUALITY_EVAL_DEPS_PATH=backend/workspace/deepeval-deps

QUALITY_EVAL_MLFLOW_ENABLED=true
QUALITY_EVAL_MLFLOW_EXPERIMENT=quality-eval
# MLFLOW_TRACKING_URI 沿用 agents/base 约定 (默认 http://127.0.0.1:8100/mlflow)
```

## 用 runner（Python 内部使用）

```python
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.services.quality_eval.runner import (
    ensure_quality_eval_deps, run_quality_eval,
)
from deeptutor.testlab_backend.services.quality_eval.schemas import (
    GoldenCase, QualityEvalRequest,
)

ensure_quality_eval_deps(settings)

cases = [
    GoldenCase(input="法国首都是哪", actual_output="法国首都是巴黎。"),
    GoldenCase(input="2+2 等于几", actual_output="2+2 等于 5。"),  # 故意错
]
req = QualityEvalRequest(
    metrics=["GEval"],
    geval_criteria="回答事实正确",
    geval_name="Factuality",
    run_name="my-eval-001",
    log_to_mlflow=True,  # 8100 起就回写，没起 graceful skip
)
result = await run_quality_eval(cases, req, settings)
# result.cases[*].metrics[*].score / .passed / .reason
```

## 支持指标（deepeval 4.3.4 子集）

| 名称 | 用途 |
|---|---|
| `Faithfulness` | RAG 忠实度 |
| `AnswerRelevancy` | 答案相关性 |
| `ContextualPrecision/Recall/Relevancy` | RAG 检索三件套 |
| `Hallucination` | 幻觉检测 |
| `Bias` / `Toxicity` | 安全指标 |
| `Summarization` | 摘要质量 |
| `GEval` | 自定义 criteria（用 G-Eval 论文实现）|
| `DAG` | 决策树式：先 BinaryJudgement 判空，非空才进 GEval 主评（省钱） |

阈值/strict_mode/concurrency 都在 req 或 settings 可覆盖。

## CLI 门禁入口（最常用）

`scripts/run_quality_eval.py`：CI/命令行最简入口，退出码 0 通过 / 1 业务失败 / 2 执行错误。

```bash
# JSONL 测试集 → 写 quality-eval 实验新 run
PYTHONPATH=. .venv/Scripts/python.exe scripts/run_quality_eval.py \
    --input tests/fixtures/quality_cases.jsonl \
    --metrics GEval --geval-criteria "回答事实正确" \
    --output .tmp/qe_result.json

# 同 run 同框:把质量分回写到既有 perf run(perf_evalscope 已写了性能分)
PYTHONPATH=. .venv/Scripts/python.exe scripts/run_quality_eval.py \
    --input tests/fixtures/quality_cases.jsonl \
    --metrics GEval --geval-criteria "answer relevancy" \
    --mlflow-run-id abcd1234 \
    --output .tmp/qe_result.json

# trace 回放:从 PG mlflow 库挑真实 trace 当 case 回评
PYTHONPATH=. .venv/Scripts/python.exe scripts/run_quality_eval.py \
    --from-trace --trace-experiment-id 11 --trace-limit 20 --trace-days 7 \
    --metrics GEval --geval-criteria "回答事实正确" \
    --output .tmp/trace_replay.json

# 门禁:pass_rate < 0.8 → exit 1;任一 case 平均 < 0.4 → exit 1
PYTHONPATH=. .venv/Scripts/python.exe scripts/run_quality_eval.py \
    --input tests/fixtures/quality_cases.jsonl \
    --metrics GEval --geval-criteria "回答事实正确" \
    --pass-rate-floor 0.8 --case-floor 0.4
```

常用参数:
- `--metrics GEval,DAG,Faithfulness` 多指标逗号分隔
- `--judge-model GLM-5.3` 临时换裁判(默认走 JUDGE_LLM_MODEL 或 LLM_MODEL)
- `--threshold 0.6` 覆盖指标及格线
- `--strict` 分数二值化降 flaky
- `--no-call-model-on-empty` case 缺 actual_output 时不调被测模型回填(默认会调主 LLM 现场产出)
- `--no-log-to-mlflow` 纯本地跑,不写 MLflow

## 同 run 同框(perf + quality 一份数据两视角)

`QualityEvalRequest.mlflow_run_id` 传入已有 perf run id → 质量分写入同一 run,跟 perf_evalscope 的 TTFT/TPS/成本并存:

```python
req = QualityEvalRequest(
    metrics=["GEval"],
    geval_criteria="答案事实正确",
    mlflow_run_id="abcd1234",  # perf_evalscope 已产生的 run_id
)
result = await run_quality_eval(cases, req, settings)
# 该 run 现在同时有 perf.* 和 quality.* 指标,出报告/比较一窗看见
```

## trace 回放(从 PG 捞真实 trace 当 case)

不依赖 MLflow 8100 server 在线,直连 PG `mlflow` 库,读 `trace_info` + `spans`:

```python
from deeptutor.testlab_backend.services.quality_eval.trace_replay import fetch_golden_cases

cases = fetch_golden_cases(
    settings,
    experiment_id=11,        # 11 = android-agent;不传 = 全实验
    limit=20,
    days=7,                  # 最近 7 天
    require_retrieval=False, # True 时只保留能提到 retrieval_context 的(RAG 三件套用)
)
result = await run_quality_eval(cases, req, settings)
```

提取规则:每个 trace 抽最后一条 human content 当 input、最后一条 ai content 当
actual_output(支持 content-block list、tool_calls 降级等);取第一个 retrieval
类 span 当 retrieval_context;按 input 去重。

PG 权限:`ai_test_platform` 账号需要 `SELECT ON trace_info, spans`(运维 GRANT 一次即可)。

## actual_output 自动回填

`GoldenCase.actual_output` 留空时,`runner._fill_actual_outputs` 会调被测模型
(`req.model` 默认主 LLM)现场产出再评分。配合 system_prompt / temperature 可定制
被测模型的行为,适用于"现场出题现场测"而不是单纯回帖黄金集。

失败时回写空串 → DAG 预设对此判 0,faithfulness 自然低分,把上游故障如实体现
到指标而不是把整条 run 挂掉。

## pytest 入口（CI 门禁）

```bash
# 只跑 offline smoke（不依赖 new-api 网关/MLflow）
.venv/Scripts/python.exe -m pytest tests/testlab_backend/test_quality_eval_smoke.py::test_geval_smoke_offline_with_fake -xvs

# 跑全量（含真实 judge smoke）
RUN_SLOW_TESTS=1 .venv/Scripts/python.exe -m pytest tests/testlab_backend/test_quality_eval_smoke.py -xvs
```

## 已知坑（沙箱 Windows）

1. **沙箱 ACL 拒写系统 Temp**。所有脚本（pip/uv、deepeval local_store、portalocker）都因此报 `FileNotFoundError`。统一 `TMPDIR=D:/A-lvrong/PythonProject/DeepTutor/.tmp/piprun` 解决。
2. **WorkBuddy sitecustomize 提前调 `tempfile.gettempdir()`** 把 tempfile 缓存"烧坏"，之后的 pip/uv 全部失败。跑安装请用 `python -S -E`（跳过 site）+ 显式 TMPDIR。
3. **deepeval 内部 rich ✨ 在 GBK 终端炸**。runner 设 `DisplayConfig(show_indicator=False, print_results=False)` 关闭动画。
4. **`uv pip install --target`** 会因沙箱临时目录问题在某阶段被 SIGTERM。重试 + 缓存复用可以完成（uv 0.12 行为）。
5. **WorkBuddy sandbox 跨进程 ACL**:bash `mkdir/touch` 的目录或文件,python 子进程**写不进去**(mkdir OK,open("w") 拒绝)。让用户场景：`--output` 路径若不存在,**由 python 自己 mkdir**;脚本/test 里也是同样的路径策略。
6. **`trace_info.request_preview` 只存前 1000 字符**,JSON 截断解析失败属正常,`trace_replay` 自带二级回退扫 `spans` 表完整 content。
7. **new-api 模型名大小写敏感**:`GLM-5.3` ≠ `glm-5.3`,judge/被测模型都要按 new-api 实际注册的写。
8. **DeepEval `initialize_model` 做严格 isinstance**:`NewApiJudgeModel` / `FakeJudge` 必须**真继承** `DeepEvalBaseLLM`,鸭子类型不认。

## 跟 MLflow 集成的细节

- **新开 run**:不传 `mlflow_run_id` → 默认写 `quality-eval` 实验,不污染原有 trace 实验
- **同 run 同框**:传 `mlflow_run_id` → resume 既有 run,质量分与 perf 分并存;**不改 experiment、不改 run_name**,沿用原 run 上下文
- Run tags: `qualityeval=true, source=deepeval, judge_model=<model>`
- 指标命名:
  - 汇总: `quality.pass_rate`, `quality.avg_score.<metric>`, `quality.min_score.<metric>`, `quality.max_score.<metric>`, `quality.pass_rate.<metric>`, `quality.total_eval_cost_usd`, `quality.duration_ms`
  - 单 case 曲线: `case.<i>.score.<metric>`,step=case index
- 每次评测写一个 `quality_eval/quality_eval_result.json` artifact
- 8100 不可达 → warning 级降级,**不阻塞评测**

## 后续路线

- [x] 同 run 同框(perf + quality 一份数据两视角) — 已支持 `mlflow_run_id` resume
- [x] DAG 指标(BinaryJudgementNode 判空 + GEval 主评)— `--metrics DAG`
- [x] trace 回放(从 PG mlflow 库挑真实 trace → GoldenCase)— `trace_replay.fetch_golden_cases` / CLI `--from-trace`
- [x] CI 门禁 CLI(`scripts/run_quality_eval.py`,退出码 0/1/2)
- [ ] FastAPI 路由接入(HTTP 触发 quality eval + 项目视图)
- [ ] 报告生成(每个 run 的 HTML 简报,贴 PR comment 用)
