"""
Word/PDF 等自由格式 API 文档 → OpenAPI 3.0 JSON 转换服务。

链路:extract_text_from_upload 抽纯文本(≤30k 字符)
    → 主文本模型(失败自动切备份链)按提示词产出 OpenAPI JSON
    → 剥离代码围栏 json.loads 校验 paths,失败携带错误回灌重试一次。
"""

import json
import logging
import re
from typing import Any

from deeptutor.testlab_backend.core.llms import (
    build_document_text_model,
    get_backup_text_model,
    is_model_timeout,
)

logger = logging.getLogger(__name__)

DOCUMENT_MODEL_REQUEST_TIMEOUT = 300


class DocumentConversionError(ValueError):
    """不包含文档、模型响应正文或请求参数的转换错误。"""


class DocumentModelTimeoutError(DocumentConversionError):
    """所有实际可用模型均未在规定时间内返回。"""

    def __init__(self) -> None:
        super().__init__(
            f"文档转换模型响应超时（单次请求超过 {DOCUMENT_MODEL_REQUEST_TIMEOUT} 秒）。"
            "请稍后重试；若长文档反复超时，请拆分文档后上传。"
        )


_CONVERT_PROMPT = """你是 API 文档结构化专家。请把下面的接口文档内容转换成合法的 OpenAPI 3.0.x JSON 对象。

硬性要求:
1. 只输出 JSON 本体,不要任何解释、Markdown 标记或代码围栏以外的文字。
2. 结构必须是:{{"openapi":"3.0.0","info":{{"title":...,"version":...}},"paths":{{...}}}},paths 不能为空。
3. paths 的键是接口路径(如 /api/v1/users),值按 HTTP 方法小写键(get/post/put/delete/patch)组织。
4. 每个 operation 尽量给出:summary(接口名称)、description、tags(按文档章节/模块分组,取第一个为主标签)、parameters(query/path/header 参数,含 name/in/required/schema.description)、requestBody(content.application/json.schema,从请求参数表/示例还原 properties 与类型)、responses(至少 "200",从响应字段表/示例还原 schema)。
5. 只收录文档里真实存在的接口,禁止臆造接口、参数、字段、类型、必填性或示例;文档未明确类型不得默认 string,required 只在文档明确标注必填时置 true。
6. 路径中的变量统一为 /users/{{id}} 形式并配同名 path parameters。
7. 若文档含统一前缀(如 /api/v1)且接口路径未自带,请补全。

接口文档内容如下:
---
{doc_text}
---
再次强调:只输出 OpenAPI JSON 对象。"""

_RETRY_PROMPT = """你上一次的输出无法通过校验,原因:{error}

请修正后重新输出完整的 OpenAPI 3.0.x JSON 对象(只输出 JSON 本体)。"""


def _strip_to_json(text: str) -> str:
    """剥掉代码围栏与首尾噪声,截取最外层 {} 区间。"""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        return fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start:end + 1]
    return text


def _validate_spec(spec: Any) -> None:
    if not isinstance(spec, dict):
        raise ValueError("输出不是 JSON 对象")
    paths = spec.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise ValueError("缺少非空的 paths 字段")
    for path, item in paths.items():
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError(f"非法路径键: {path!r}(须以 / 开头)")
        if not isinstance(item, dict):
            raise ValueError(f"路径 {path} 的内容不是对象")


def _get_model():
    model = build_document_text_model()
    backup = get_backup_text_model()
    return model.with_fallbacks([backup]) if backup is not None else model


_HTTP_METHODS = ("get", "post", "put", "delete", "patch", "options", "head", "trace")
_METHODS_WITH_BODY = ("post", "put", "patch")


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _body_properties(op: dict[str, Any]) -> dict[str, Any]:
    content = _as_dict(_as_dict(op.get("requestBody")).get("content"))
    for media in ("application/json", "application/x-www-form-urlencoded"):
        schema = _as_dict(_as_dict(content.get(media)).get("schema"))
        props = schema.get("properties")
        if isinstance(props, dict):
            return props
    for media_body in content.values():
        schema = _as_dict(_as_dict(media_body).get("schema"))
        props = schema.get("properties")
        if isinstance(props, dict):
            return props
    return {}


def _has_success_schema(op: dict[str, Any]) -> bool:
    responses = _as_dict(op.get("responses"))
    for code, resp in responses.items():
        if not str(code).startswith(("2", "default")):
            continue
        for media_body in _as_dict(_as_dict(resp).get("content")).values():
            if _as_dict(media_body).get("schema"):
                return True
    return False


def _first_tag(op: dict[str, Any]) -> str:
    tags = op.get("tags")
    if isinstance(tags, str):
        return tags
    if isinstance(tags, list) and tags:
        first = tags[0]
        return first if isinstance(first, str) else str(first)
    return ""


def analyze_openapi_coverage(spec: dict[str, Any]) -> dict[str, Any]:
    """区分可定向补齐的问题与普通提示，不减少信息来美化提示数量。"""
    refinements = {
        (entry.get("method"), entry.get("path")): entry
        for entry in spec.get("x-testlab-refinements", [])
        if isinstance(entry, dict)
    }
    rows: list[dict[str, Any]] = []
    for path, item in _as_dict(spec.get("paths")).items():
        if not isinstance(item, dict):
            continue
        for method, op in item.items():
            if not isinstance(method, str) or method.lower() not in _HTTP_METHODS or not isinstance(op, dict):
                continue
            raw_params = op.get("parameters")
            params = raw_params if isinstance(raw_params, list) else []
            issues: list[dict[str, str]] = []

            def issue(code: str, field: str, message: str, *, info: bool = False) -> None:
                issues.append({
                    "code": code, "field": field, "message": message,
                    "severity": "info" if info else "review",
                })

            if not _has_success_schema(op):
                issue("missing_response_schema", "responses", "缺少响应结构，需对照原文补齐或人工确认")
            body_props = _body_properties(op)
            declared_paths = {
                param.get("name") for param in params
                if isinstance(param, dict) and param.get("in") == "path" and param.get("required") is True
            }
            for variable in sorted(set(re.findall(r"\{([^{}]+)\}", path))):
                if variable not in declared_paths:
                    issue("required_path_parameter", "parameters", f"缺少必填 path 参数: {variable}")
            if method.lower() in _METHODS_WITH_BODY and not op.get("requestBody"):
                issue("missing_request_body", "requestBody", "缺少请求体定义")
            if not params and not body_props:
                issue(
                    "missing_parameters", "parameters", "未发现参数，需确认文档是否确实无参数",
                    info=method.lower() not in _METHODS_WITH_BODY,
                )
            body_types = {
                value.get("type") for value in body_props.values()
                if isinstance(value, dict) and isinstance(value.get("type"), str)
            }
            if body_props and not body_types:
                issue("missing_field_types", "requestBody", "字段类型未在原文明确标注，不自动生成 string", info=True)
            if body_props and body_types == {"string"}:
                issue("unverified_field_types", "requestBody", "字段均为 string，需核对是否为模型推断", info=True)

            meta = refinements.get((method.upper(), path), {"status": "not_required", "source": []})
            key = (method.upper(), path)
            summary = op.get("summary")
            rows.append({
                "method": key[0],
                "path": path,
                "summary": summary if isinstance(summary, str) else "",
                "tag": _first_tag(op),
                "parameter_count": len(params) + len(body_props),
                "warnings": [entry["message"] for entry in issues],
                "issues": issues,
                "severity": "review" if any(entry["severity"] == "review" for entry in issues) else "info",
                "refinement": meta,
            })
    rows.sort(key=lambda r: (r["tag"], r["path"], r["method"]))
    return {
        "rows": rows,
        "summary": {
            "total": len(rows),
            "need_review": sum(row["severity"] == "review" for row in rows),
            "info_count": sum(row["severity"] == "info" for row in rows),
        },
    }


async def convert_doc_text_to_openapi(doc_text: str, filename: str) -> dict[str, Any]:
    """把抽取出的文档文本转换为 OpenAPI spec dict;失败抛 ValueError。"""
    if not doc_text.strip():
        raise ValueError("文档文本为空,无法转换")

    model = _get_model()
    bounded_model = model.bind(timeout=DOCUMENT_MODEL_REQUEST_TIMEOUT)
    messages: list[dict[str, str]] = [
        {"role": "user", "content": _CONVERT_PROMPT.format(doc_text=doc_text)},
    ]
    last_error = "未知错误"
    for attempt in range(2):
        logger.info("API 文档转换模型调用开始: attempt=%d input_chars=%d", attempt + 1, len(doc_text))
        try:
            response = await bounded_model.ainvoke(messages)
        except Exception as exc:
            logger.error(
                "API 文档转换模型调用失败: attempt=%d error_type=%s",
                attempt + 1, type(exc).__name__,
            )
            if is_model_timeout(exc):
                raise DocumentModelTimeoutError() from exc
            raise DocumentConversionError("文档转换模型暂不可用，请稍后重试") from exc
        content = response.content
        if not isinstance(content, str):
            content = "".join(
                block.get("text", "") for block in content if isinstance(block, dict)
            )
        raw = _strip_to_json(content)
        try:
            spec = json.loads(raw)
            _validate_spec(spec)
            logger.info(
                "API 文档转换成功: paths=%d attempt=%d",
                len(spec["paths"]), attempt + 1,
            )
            from deeptutor.testlab_backend.services.api_doc_refinement import (
                refine_openapi_information,
                required_path_parameters_missing,
            )

            refined = await refine_openapi_information(spec, doc_text, model)
            unresolved = len(required_path_parameters_missing(refined))
            logger.info("API 文档定向补充完成: unresolved_path_parameters=%d", unresolved)
            return refined
        except (json.JSONDecodeError, ValueError) as e:
            last_error = str(e)[:500]
            logger.warning("API 文档转换校验失败(第 %d 次): %s", attempt + 1, last_error)
            messages = [
                {"role": "user", "content": _CONVERT_PROMPT.format(doc_text=doc_text)},
                {"role": "assistant", "content": content[:2000]},
                {"role": "user", "content": _RETRY_PROMPT.format(error=last_error)},
            ]
    raise ValueError(f"LLM 两轮转换均未产出合法 OpenAPI 文档: {last_error}")
