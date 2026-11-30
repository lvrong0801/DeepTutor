"""CI 门禁 CLI：跑 DeepEval 质量评测，按 pass_rate / 单 case 阈值给退出码。

设计定位：
- 给 CI / 命令行一个最直接的入口，不用拉起 FastAPI 服务。
- 输入：JSONL（每行一条 GoldenCase）或 JSON（数组 / {"cases": [...]}）。
- 输出：JSON 落盘 + 控制台摘要；退出码 0 通过 / 1 业务失败 / 2 执行错误。
- 支持 --mlflow-run-id 把质量分回写到既有 perf run（同 run 同框）。
- 支持 --from-trace 直接从 PG mlflow 库捞真实 trace 当 case（trace_replay）。

不依赖 deeptutor.testlab_backend.config.settings（那个会拉起 services/agents
依赖链，沙箱上撞 asgiref / DPAPI / SQLAlchemy greenlet）——改为
build_light_settings() 用 SimpleNamespace 拼 runner/judge/mlflow_logger 真正需要的字段，
全部从 env 读取（沿用项目裸 key、大小写不敏感约定）。

用法示例：
    # 1) 最简：JSONL 评测 + 写 quality-eval 实验新 run
    PYTHONPATH=. .venv/Scripts/python.exe scripts/run_quality_eval.py \
        --input tests/fixtures/quality_cases.jsonl \
        --metrics GEval --geval-criteria "回答事实正确" \
        --output .tmp/quality_run.json

    # 2) 同 run 同框：质量分合并到既有 perf run
    PYTHONPATH=. .venv/Scripts/python.exe scripts/run_quality_eval.py \
        --input tests/fixtures/quality_cases.jsonl \
        --metrics GEval --geval-criteria "answer relevancy" \
        --mlflow-run-id abcd1234 --output .tmp/quality_run.json

    # 3) trace 回放：从 PG 真实 Android-Agent 调用挑 20 条回评
    PYTHONPATH=. .venv/Scripts/python.exe scripts/run_quality_eval.py \
        --from-trace --trace-experiment-id 11 --trace-limit 20 --trace-days 7 \
        --metrics GEval --geval-criteria "回答事实正确" \
        --output .tmp/trace_replay.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable, Optional

# ---------------------------------------------------------------------------
# 沙箱 Windows 启动前置：在 import 任何 deeptutor.* 之前，先把 TMPDIR 等环境变量指到
# 当前仓库可写目录，否则 tempfile/cache 那波 "FileNotFoundError: No usable temporary
# directory" 会撞上（WorkBuddy sitecustomize 把 tempfile.gettempdir() 缓存搞坏）。
# 注意：必须在 import runner 之前发生，因为 runner 间接 import 的某个模块一加载
# 就可能调 tempfile。
# ---------------------------------------------------------------------------
_REPO_ROOT = Path(__file__).resolve().parents[1]
_PIPRUN = _REPO_ROOT / ".tmp" / "piprun"
_PIPRUN.mkdir(parents=True, exist_ok=True)
for _var in ("TMPDIR", "TEMP", "TMP"):
    os.environ.setdefault(_var, str(_PIPRUN))
# utf-8 IO,否则 print 中文到 GBK 控制台会 UnicodeEncodeError
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

# 让脚本能从仓库根 import deeptutor.*
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

logger = logging.getLogger("run_quality_eval")


# ---------------------------------------------------------------------------
# 轻量 settings:只覆盖 runner/judge/mlflow_logger 实际读到的字段
# ---------------------------------------------------------------------------

def build_light_settings(judge_model_override: Optional[str] = None,
                         threshold_override: Optional[float] = None) -> SimpleNamespace:
    """用 SimpleNamespace 拼一个 settings 给 runner 用。

    只暴露 runner/judge/mlflow_logger 真正访问的字段;都直接读环境变量
    (项目约定:裸 key、大小写不敏感,pydantic-settings 同款 fallback)。

    参数:
        judge_model_override: 命令行 --judge-model 覆盖,优先级最高
        threshold_override:   命令行 --threshold 覆盖,优先级最高
    """
    e = os.environ.get
    ns = SimpleNamespace(
        # DeepEval 隔离依赖目录(settings.quality_eval_deps_path;runner 用)
        quality_eval_deps_path=e("QUALITY_EVAL_DEPS_PATH", "backend/workspace/deepeval-deps"),

        # judge 裁判模型(judge.build_judge_model)
        judge_llm_api_base=e("JUDGE_LLM_API_BASE") or e("LLM_API_BASE"),
        judge_llm_api_key=e("JUDGE_LLM_API_KEY") or e("LLM_API_KEY"),
        judge_llm_model=judge_model_override or e("JUDGE_LLM_MODEL") or e("LLM_MODEL"),

        # 主 LLM(judge fallback + actual_output 回填)
        llm_api_base=e("LLM_API_BASE"),
        llm_api_key=e("LLM_API_KEY"),
        llm_model=e("LLM_MODEL"),

        # 评测行为
        quality_eval_threshold=(
            threshold_override
            if threshold_override is not None
            else float(e("QUALITY_EVAL_THRESHOLD", "0.5"))
        ),
        quality_eval_strict=e("QUALITY_EVAL_STRICT", "0") in {"1", "true", "True"},
        quality_eval_max_concurrency=int(e("QUALITY_EVAL_MAX_CONCURRENCY", "10")),
        quality_eval_mlflow_enabled=e("QUALITY_EVAL_MLFLOW_ENABLED", "1") not in {"0", "false", "False"},
        quality_eval_mlflow_experiment=e("QUALITY_EVAL_MLFLOW_EXPERIMENT", "quality-eval"),

        # trace_replay 用的 PG(读 mlflow 库)
        postgres_host=e("POSTGRES_HOST", "localhost"),
        postgres_port=int(e("POSTGRES_PORT", "5432")),
        postgres_user=e("POSTGRES_USER", "postgres"),
        postgres_password=e("POSTGRES_PASSWORD", "postgres"),
    )
    return ns


# ---------------------------------------------------------------------------
# 输入解析
# ---------------------------------------------------------------------------

def load_cases_from_file(path: Path) -> list[dict[str, Any]]:
    """读 JSONL(每行一个 GoldenCase dict)或 JSON(数组 或 {"cases": [...]})。

    返回的是 dict 列表,不是 GoldenCase —— 让 runner 内部去 pydantic 校验,
    出错信息更聚焦在具体行号。
    """
    if not path.exists():
        raise FileNotFoundError(f"输入文件不存在: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []

    # 优先按 JSONL 解析(每行一个 JSON)
    if path.suffix.lower() == ".jsonl" or "\n" in text and not text.lstrip().startswith("["):
        cases: list[dict[str, Any]] = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(f"{path.name}:{lineno} JSON 解析失败: {e}") from e
            if not isinstance(obj, dict):
                raise ValueError(f"{path.name}:{lineno} 必须是 JSON 对象,得到: {type(obj).__name__}")
            cases.append(obj)
        return cases

    # 否则按 JSON 解析(顶层数组 或 {"cases": [...]})
    data = json.loads(text)
    if isinstance(data, list):
        cases = data
    elif isinstance(data, dict) and "cases" in data and isinstance(data["cases"], list):
        cases = data["cases"]
    else:
        raise ValueError(
            f"{path.name}: 期望顶层是数组 或 {{'cases': [...]}},得到 keys={list(data.keys()) if isinstance(data, dict) else type(data).__name__}"
        )
    for i, c in enumerate(cases):
        if not isinstance(c, dict) or "input" not in c:
            raise ValueError(f"{path.name}: 第 {i} 条缺 'input' 字段")
    return cases


def load_cases_from_trace(
    settings: SimpleNamespace,
    *,
    experiment_id: Optional[int],
    limit: int,
    days: Optional[int],
    require_retrieval: bool,
) -> list[dict[str, Any]]:
    """从 PG mlflow 库 trace_replay 拉真实 trace → GoldenCase dict 列表。"""
    from deeptutor.testlab_backend.services.quality_eval.trace_replay import (
        fetch_golden_cases,
    )

    golden = fetch_golden_cases(
        settings,  # type: ignore[arg-type]
        experiment_id=experiment_id,
        limit=limit,
        days=days,
        require_retrieval=require_retrieval,
    )
    return [g.model_dump() for g in golden]


# ---------------------------------------------------------------------------
# CLI 主流程
# ---------------------------------------------------------------------------

def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="run_quality_eval.py",
        description="DeepEval 质量评测 CI 门禁(退出码 0 通过 / 1 业务失败 / 2 执行错误)",
    )

    # ---- 输入(case)----
    src = p.add_argument_group("输入")
    src.add_argument("--input", type=Path, help="JSONL/JSON 测试集文件路径(与 --from-trace 二选一)")
    src.add_argument("--from-trace", action="store_true",
                     help="从 PG mlflow 库拉真实 trace 作为 case(给 trace_replay)")
    src.add_argument("--trace-experiment-id", type=int, default=None,
                     help="trace 回放:只看这个 experiment_id(如 11=android-agent);不指定=全部")
    src.add_argument("--trace-limit", type=int, default=50,
                     help="trace 回放:最多拉多少条 (默认 50)")
    src.add_argument("--trace-days", type=int, default=14,
                     help="trace 回放:只拉最近 N 天 (默认 14;0 = 不限)")
    src.add_argument("--require-retrieval-context", action="store_true",
                     help="trace 回放:只保留能提取到 retrieval_context 的 trace(RAG 三件套用)")

    # ---- 评测配置 ----
    ev = p.add_argument_group("评测配置")
    ev.add_argument("--metrics", type=str, default="GEval",
                    help="逗号分隔指标,例: 'GEval' / 'GEval,Faithfulness' / 'DAG' (默认 GEval)")
    ev.add_argument("--geval-criteria", type=str, default=None,
                    help="GEval / DAG 指标必填的评分准则,例: '回答事实正确'")
    ev.add_argument("--geval-name", type=str, default="CustomCriteria", help="GEval 指标名 (默认 CustomCriteria)")
    ev.add_argument("--judge-model", type=str, default=None,
                    help="覆盖 judge 裁判模型名(不指定则用 JUDGE_LLM_MODEL 或 LLM_MODEL)")
    ev.add_argument("--threshold", type=float, default=None,
                    help="覆盖指标及格线(默认 settings.quality_eval_threshold=0.5)")
    ev.add_argument("--strict", action="store_true", help="开启 strict_mode(分数二值化,降 flaky)")
    ev.add_argument("--no-call-model-on-empty", action="store_true",
                    help="case.actual_output 为空时,不调被测模型回填 (默认会调 settings.llm_model 现场产出)")

    # ---- MLflow 回写 ----
    ml = p.add_argument_group("MLflow 回写")
    ml.add_argument("--mlflow-experiment", type=str, default=None,
                    help="覆盖 MLflow 实验名(默认 settings.quality_eval_mlflow_experiment=quality-eval)")
    ml.add_argument("--mlflow-run-id", type=str, default=None,
                    help="传入既有 run_id 时把质量分 resume 写入该 run(同 run 同框,perf+quality 一窗)")
    ml.add_argument("--run-name", type=str, default=None, help="MLflow run 名(默认 eval-<ts>)")
    ml.add_argument("--no-log-to-mlflow", action="store_true", help="不回写 MLflow(纯本地跑)")

    # ---- 门禁与输出 ----
    gate = p.add_argument_group("门禁 / 输出")
    gate.add_argument("--pass-rate-floor", type=float, default=0.5,
                      help="整批 pass_rate 下限,低于此判 exit 1 (默认 0.5)")
    gate.add_argument("--case-floor", type=float, default=None,
                      help="单条 case 平均分下限,任一 case 低于此判 exit 1 (默认不启用)")
    gate.add_argument("--output", type=Path, default=None,
                      help="评测结果 JSON 落盘路径 (默认不打文件,只控制台摘要)")
    gate.add_argument("--verbose", action="store_true", help="DEBUG 日志")

    return p.parse_args(argv)


def _print_summary(res: Any, *, verbose: bool) -> None:
    """控制台摘要(避免与 rich ✨ 冲突,纯 ASCII)。"""
    print(f"\n{'='*70}")
    print(f"  DeepEval 质量评测: exp={res.experiment} run={res.run_name}")
    if res.mlflow_run_id:
        print(f"  MLflow: run_id={res.mlflow_run_id} uri={res.mlflow_tracking_uri}")
    print(f"  cases: {res.total_cases}  passed: {res.passed_cases}  pass_rate: {res.pass_rate*100:.1f}%")
    print(f"  duration: {res.duration_ms:.1f} ms  judge_cost: ${res.total_eval_cost_usd:.4f}")
    if res.judge_model:
        print(f"  judge_model: {res.judge_model}")
    print(f"{'='*70}")
    if res.metric_summary:
        print(f"  {'metric':<32} {'avg':>6} {'min':>6} {'max':>6} {'pass_rate':>10}")
        for name, agg in res.metric_summary.items():
            print(
                f"  {name:<32} {agg['avg']:>6.3f} {agg['min']:>6.3f} {agg['max']:>6.3f} "
                f"{agg.get('pass_rate',0.0)*100:>9.1f}%"
            )
        print(f"{'='*70}")
    # 列出失败 case(便于 CI 排错)
    fails = [c for c in res.cases if not c.overall_passed]
    if fails:
        print(f"  未达标 case ({len(fails)}/{res.total_cases}):")
        for i, c in enumerate(fails[:5]):
            print(f"   [{i}] input={c.input[:60]!r}")
            for ms in c.metrics:
                mark = "PASS" if ms.passed else "FAIL"
                print(f"       [{mark}] {ms.metric}: {ms.score:.3f} (thr={ms.threshold:.2f})")
        if len(fails) > 5:
            print(f"   ... ({len(fails)-5} more)")
        print(f"{'='*70}")
    if verbose:
        for i, c in enumerate(res.cases):
            print(f"  [case {i}] input={c.input!r}")
            print(f"           output={c.actual_output!r}")
            for ms in c.metrics:
                print(f"           {ms.metric}: score={ms.score:.3f} thr={ms.threshold:.2f} "
                      f"passed={ms.passed} reason={(ms.reason or '')[:120]}")


async def _amain(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # 关掉第三方废话
    for noisy in ("httpx", "urllib3", "deepeval", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # ---- settings(轻量版,不走完整 Settings) ----
    settings = build_light_settings(
        judge_model_override=args.judge_model,
        threshold_override=args.threshold,
    )

    # strict 显式覆盖(--strict flag)
    if args.strict:
        settings.quality_eval_strict = True

    # ---- 加载 case ----
    if args.from_trace:
        logger.info("trace 回放: experiment_id=%s limit=%d days=%s",
                    args.trace_experiment_id, args.trace_limit, args.trace_days)
        cases_raw = load_cases_from_trace(
            settings,
            experiment_id=args.trace_experiment_id,
            limit=args.trace_limit,
            days=args.trace_days if args.trace_days > 0 else None,
            require_retrieval=args.require_retrieval_context,
        )
    elif args.input:
        try:
            cases_raw = load_cases_from_file(args.input)
        except (FileNotFoundError, ValueError) as e:
            logger.error("载入 case 失败: %s", e)
            return 2
    else:
        logger.error("必须指定 --input <file> 或 --from-trace")
        return 2

    if not cases_raw:
        logger.error("载入 0 条 case,无可评测内容")
        return 2

    # ---- 构造 runner 输入 ----
    from deeptutor.testlab_backend.services.quality_eval.runner import (
        ensure_quality_eval_deps,
        run_quality_eval,
    )
    from deeptutor.testlab_backend.services.quality_eval.schemas import (
        GoldenCase,
        QualityEvalRequest,
    )

    if not ensure_quality_eval_deps(settings):
        logger.error("DeepEval 隔离依赖缺失: %s", settings.quality_eval_deps_path)
        return 2

    cases = [GoldenCase(**{k: v for k, v in c.items() if k in GoldenCase.model_fields}) for c in cases_raw]
    metrics = [m.strip() for m in args.metrics.split(",") if m.strip()]
    if not metrics:
        logger.error("--metrics 解析后为空")
        return 2

    # 校验 GEval/DAG 必要条件
    needs_geval_criteria = any(m in ("GEval", "DAG") for m in metrics)
    if needs_geval_criteria and not args.geval_criteria:
        logger.error("metrics 含 GEval/DAG 时必须提供 --geval-criteria")
        return 2

    req = QualityEvalRequest(
        metrics=metrics,  # type: ignore[arg-type]
        threshold=args.threshold,
        strict=True if args.strict else None,
        geval_criteria=args.geval_criteria,
        geval_name=args.geval_name,
        model=(
            settings.llm_model
            if args.no_call_model_on_empty is False
            else None  # 禁回填 → runner._fill_actual_outputs 走得更直白
        ),
        log_to_mlflow=not args.no_log_to_mlflow,
        mlflow_experiment=args.mlflow_experiment,
        run_name=args.run_name,
        mlflow_run_id=args.mlflow_run_id,
    )

    # ---- 跑评测 ----
    try:
        result = await run_quality_eval(cases, req, settings)
    except Exception as e:  # noqa: BLE001
        logger.exception("run_quality_eval 执行失败")
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    # ---- 输出 ----
    _print_summary(result, verbose=args.verbose)
    if args.output:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"结果已落盘: {args.output}")
        except PermissionError as e:
            # WorkBuddy sandbox 已知坑:跨进程 ACL(bash mkdir 的目录 python 写不进去,
            # 反之亦然)。给清晰错误,不阻塞 CI 主流程。
            logger.error(
                "落盘到 %s 被拒(PermissionError)。WorkBuddy sandbox 下,确保 --output 由本 "
                "python 进程自己 mkdir 创建,或先用 python -c \"from pathlib import Path; "
                "Path('<dir>').mkdir(exist_ok=True)\" 单独建父目录。原始异常: %s",
                args.output, e,
            )
            # 不 raise:门禁 exit code 仍按业务结果返回

    # ---- 门禁 ----
    if result.pass_rate < args.pass_rate_floor:
        logger.error("门禁失败: pass_rate=%.2f < floor=%.2f",
                     result.pass_rate, args.pass_rate_floor)
        return 1

    if args.case_floor is not None:
        for i, c in enumerate(result.cases):
            if not c.metrics:
                continue
            avg = sum(ms.score for ms in c.metrics) / len(c.metrics)
            if avg < args.case_floor:
                logger.error(
                    "门禁失败: case[%d] avg=%.2f < case_floor=%.2f (input=%.50s)",
                    i, avg, args.case_floor, c.input,
                )
                return 1

    logger.info("门禁通过: pass_rate=%.2f >= floor=%.2f", result.pass_rate, args.pass_rate_floor)
    return 0


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(_amain(args))
    except KeyboardInterrupt:
        print("中断", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
