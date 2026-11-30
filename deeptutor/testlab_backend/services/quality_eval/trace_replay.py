"""LangGraph trace 回放：从 PG mlflow 库捞真实 trace → GoldenCase。

设计要点：
- 直连 PG（不依赖 MLflow 8100 server 在线—— 经常没起）。读 trace_info 表
  （含 request_preview/response_preview）+ spans 表（含完整 content）。
- 只读、最小侵入：不 INSERT/UPDATE，纯 SELECT；只读账号 ai_test_platform 无
  trace_info 权限时报错给使用前提示，让运维自己用 owner 账号或显式授权。
- LangGraph messages 结构 → 抽最后一条 human content 当 input，最后一条 ai
  content 当 actual_output；调用 trace 中第一个 retrieval 类 span 的 content 当
  retrieval_context（若存在），供 RAG 三件套评分。
- 用法：
    cases = fetch_golden_cases(
        settings, experiment_id=11, limit=20, days=14,
    )
    result = await run_quality_eval(cases, req, settings)
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from .schemas import GoldenCase

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# LangGraph messages 抽取
# ---------------------------------------------------------------------------

def _flatten_content(content: Any) -> Optional[str]:
    """LangChain/LangGraph content 支持三种形态：
    - str：直接返回
    - list of {"type": "text", "text": str}：拼接 text（LangChain content-block 格式）
    - 其他：None
    """
    if isinstance(content, str) and content.strip():
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                t = part.get("text")
                if isinstance(t, str) and t.strip():
                    parts.append(t.strip())
        if parts:
            return "\n\n".join(parts)
    return None


def _last_role_content(messages: list[dict[str, Any]], role: str) -> Optional[str]:
    """从 LangGraph/OpenAI messages list 取最后一条指定 role 的 content。

    role 别名兼容：LangGraph 用 "human"/"ai"，OpenAI 用 "user"/"assistant"。
    """
    aliases = {
        "human": {"human", "user"},
        "ai": {"ai", "assistant"},
        "system": {"system"},
        "tool": {"tool"},
    }
    accepted = aliases.get(role, {role})
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        msg_role = msg.get("type") or msg.get("role")
        if msg_role in accepted:
            flat = _flatten_content(msg.get("content"))
            if flat:
                return flat
    return None


def _extract_from_preview(preview_json: str) -> tuple[Optional[str], Optional[str]]:
    """从 trace_info.request_preview/response_preview 提取 (input, actual_output)。

    约定 request_preview/response_preview = chunk 化截断的 messages（MLflow 只存前 1000
    字符），能解出就给；JSON 不合法就 (None, None) 让上层走 spans 提取。
    """
    try:
        data = json.loads(preview_json)
    except Exception:
        return None, None
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        return None, None
    input_text = _last_role_content(messages, "human")
    output_text = _last_role_content(messages, "ai")
    return input_text, output_text


def _extract_from_span_content(content: str) -> tuple[Optional[str], Optional[str]]:
    """从 span.content（OTel 风格 JSON）提取 (input, actual_output)。

    LangGraph autolog 会把 `attributes` 里塞 `mlflow.span.inputs`/`mlflow.span.outputs`
    JSON 字符串；ChatOpenAI span 是 LangChain ChatOpenAI 格式：
        inputs.messages / outputs.generations[0].message.content
    root CHAIN span（agent 本身）则通常含完整 messages。
    """
    try:
        data = json.loads(content)
    except Exception:
        return None, None
    attrs = data.get("attributes") if isinstance(data, dict) else None
    if not isinstance(attrs, dict):
        return None, None

    input_text: Optional[str] = None
    output_text: Optional[str] = None

    # 1) mlflow.spanInputs / mlflow.spanOutputs（两种 key 命名都查）
    raw_in = attrs.get("mlflow.spanInputs") or attrs.get("mlflow.span.inputs")
    raw_out = attrs.get("mlflow.spanOutputs") or attrs.get("mlflow.span.outputs")
    if raw_in:
        try:
            in_data = json.loads(raw_in) if isinstance(raw_in, str) else raw_in
            msgs = in_data.get("messages") if isinstance(in_data, dict) else None
            if isinstance(msgs, list):
                input_text = _last_role_content(msgs, "human")
            if not input_text and isinstance(in_data, str):
                input_text = in_data.strip()
        except Exception:
            pass
    if raw_out:
        try:
            out_data = json.loads(raw_out) if isinstance(raw_out, str) else raw_out
            # 形态 A: {"choices": [{"message": {"role": "assistant", "content": ...}}]}
            if isinstance(out_data, dict) and "choices" in out_data:
                choices = out_data.get("choices") or []
                if choices:
                    msg = (choices[0] or {}).get("message") or {}
                    c = _flatten_content(msg.get("content"))
                    if c:
                        output_text = c
                    # 模型走 tool_calls 时 content 可能是 None —— 退而求其次把
                    # tool_calls 的 args 串也算作 output（agent 场景常见）
                    if not output_text:
                        tcs = msg.get("tool_calls") or []
                        if tcs:
                            parts = []
                            for tc in tcs:
                                fn = (tc.get("function") or {})
                                name = fn.get("name") or ""
                                args = fn.get("arguments") or ""
                                if name:
                                    parts.append(f"[tool_call] {name}({args[:200]})")
                            if parts:
                                output_text = "\n".join(parts)

            # 形态 B: {"messages": [...]}
            if not output_text:
                msgs = out_data.get("messages") if isinstance(out_data, dict) else None
                if isinstance(msgs, list):
                    output_text = _last_role_content(msgs, "ai")
            if not output_text and isinstance(out_data, str):
                output_text = out_data.strip()
        except Exception:
            pass

    # 2) LangChain generations（备用路径）
    if not output_text and isinstance(raw_out, dict):
        gens = raw_out.get("generations") or []
        if isinstance(gens, list) and gens:
            first = gens[0]
            if isinstance(first, dict):
                msg = first.get("message") or first
                if isinstance(msg, dict):
                    c = _flatten_content(msg.get("content"))
                    if c:
                        output_text = c

    return input_text, output_text


# ---------------------------------------------------------------------------
# PG 读取
# ---------------------------------------------------------------------------

def _make_pg_conninfo(settings) -> str:
    """构造同步 PG 连接串。读 mlflow 库（不是 ai_test_platform_db）。

    PG 账号直接复用主 settings.postgres_* （ai_test_platform）。注意：该账号对某些
    trace 表没有 SELECT 权限——遇到 permission denied 时调用方要给清晰提示让运维
    用 owner（mlflow）账号或 GRANT 一次。
    """
    return (
        f"host={settings.postgres_host} port={settings.postgres_port} "
        f"user={settings.postgres_user} password={settings.postgres_password} "
        f"dbname=mlflow"
    )


def fetch_golden_cases(
    settings,
    *,
    experiment_id: Optional[int] = None,
    limit: int = 50,
    days: Optional[int] = 14,
    trace_status: str = "OK",
    require_retrieval: bool = False,
) -> list[GoldenCase]:
    """从 MLflow trace_info + spans 表捞最近 trace，构造成 GoldenCase 列表。

    参数：
        experiment_id: 只捞这个实验（None = 全实验；常用值：11=android-agent、
                       7=testcase-agent 等，参考 2026-11-15 摸底的实验名表）
        limit:         最多取多少条
        days:          只捞最近 N 天（None = 不限）
        trace_status:  只要 status=OK 的 trace
        require_retrieval: True 时只保留能提取到 retrieval_context 的（供 RAG 三件套）

    返回：
        可喂给 run_quality_eval 的 GoldenCase 列表（已去重 input，空的跳过）。
    """
    try:
        import psycopg  # type: ignore  # 主 venv 有 psycopg3
        _connect = psycopg.connect
    except ImportError:
        try:
            import psycopg2  # type: ignore
            _connect = psycopg2.connect
        except ImportError as e:
            raise RuntimeError(
                "trace_replay 需要同步 PG 驱动（psycopg 或 psycopg2）。"
                "主 venv 已有 asyncpg（异步）但同步未装；"
                "可 uv pip install 'psycopg[binary]' 到主 venv。"
            ) from e

    conninfo = _make_pg_conninfo(settings)

    where = ["status = %s"]
    params: list[Any] = [trace_status]
    if experiment_id is not None:
        where.append("experiment_id = %s")
        params.append(experiment_id)
    if days is not None:
        # timestamp_ms 是 bigint；Python 计算阈值避免 PG numeric 溢出 int4
        import time as _time
        threshold_ms = int((_time.time() - days * 86400) * 1000)
        where.append("timestamp_ms >= %s")
        params.append(threshold_ms)

    sql_trace = f"""
        SELECT request_id, experiment_id, timestamp_ms,
               request_preview, response_preview
        FROM trace_info
        WHERE {' AND '.join(where)}
        ORDER BY timestamp_ms DESC
        LIMIT %s
    """
    params.append(limit)

    logger.info("trace_replay 拉取: experiment=%s limit=%d days=%s",
                experiment_id, limit, days)

    cases: list[GoldenCase] = []
    seen_inputs: set[str] = set()
    try:
        conn = _connect(conninfo)
        try:
            with conn.cursor() as cur:
                cur.execute(sql_trace, params)
                rows = cur.fetchall()
                logger.info("trace_replay 拉到 %d 条候选 trace", len(rows))

                for request_id, exp_id, ts_ms, req_prev, resp_prev in rows:
                    # 1) preview 提取快路径（成功就走，省 spans 查询）
                    input_text, output_text = _extract_from_preview(req_prev)
                    if not input_text and resp_prev:
                        input_text, _ = _extract_from_preview(resp_prev)
                    if not output_text and resp_prev:
                        _, output_text = _extract_from_preview(resp_prev)

                    # 2) preview 被 truncate 时——按 type 优先级扫 spans：chat_model → chain
                    if not output_text:
                        try:
                            cur.execute(
                                """
                                SELECT content, type FROM spans
                                WHERE trace_id = %s
                                ORDER BY
                                  CASE WHEN type = 'CHAT_MODEL' THEN 0
                                       WHEN type = 'CHAIN' AND name = 'model' THEN 1
                                       ELSE 2 END,
                                  start_time_unix_nano ASC
                                LIMIT 5
                                """,
                                (request_id,),
                            )
                            for content, _t in cur.fetchall():
                                _in, _out = _extract_from_span_content(content)
                                if _out:
                                    output_text = _out
                                    if not input_text and _in:
                                        input_text = _in
                                    break
                        except Exception as e:  # noqa: BLE001
                            logger.debug("spans content 解析失败(%s): trace=%s", e, request_id)

                    if not input_text:
                        continue

                    # 去重 input（同一 prompt 多次跑只留最新一条）
                    norm = input_text.strip().lower()
                    if norm in seen_inputs:
                        continue
                    seen_inputs.add(norm)

                    # retrieval_context：取 spans 里第一条 type 含 retriev 的 content
                    retrieval_ctx: Optional[list[str]] = None
                    try:
                        cur.execute(
                            """
                            SELECT content FROM spans
                            WHERE trace_id = %s
                              AND (type ILIKE %s OR name ILIKE %s)
                            ORDER BY start_time_unix_nano ASC
                            LIMIT 1
                            """,
                            (request_id, "%retriev%", "%retriev%"),
                        )
                        r = cur.fetchone()
                        if r and r[0]:
                            retrieval_ctx = [r[0]]
                    except Exception as e:  # noqa: BLE001
                        logger.debug("spans 查询失败(%s): trace=%s", e, request_id)

                    if require_retrieval and not retrieval_ctx:
                        continue

                    cases.append(GoldenCase(
                        input=input_text,
                        actual_output=output_text or "",
                        retrieval_context=retrieval_ctx,
                        additional_metadata={
                            "mlflow_request_id": request_id,
                            "mlflow_experiment_id": exp_id,
                            "mlflow_timestamp_ms": ts_ms,
                        },
                    ))
        finally:
            conn.close()
    except Exception as e:
        msg = str(e)
        if "permission denied" in msg.lower():
            raise RuntimeError(
                "trace_replay 读 mlflow 库被拒。当前 PG 账号 "
                f"{settings.postgres_user} 对 trace_info/spans 无 SELECT 权限；"
                "请用 owner 账号（mlflow）连接或让管理员执行："
                "GRANT SELECT ON trace_info, spans TO %s;" % settings.postgres_user
            ) from e
        raise

    logger.info("trace_replay 构造 GoldenCase: %d 条", len(cases))
    return cases
