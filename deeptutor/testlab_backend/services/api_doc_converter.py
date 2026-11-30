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

from deeptutor.testlab_backend.core.llms import get_backup_text_model, get_text_model

logger = logging.getLogger(__name__)

_CONVERT_PROMPT = """你是 API 文档结构化专家。请把下面的接口文档内容转换成合法的 OpenAPI 3.0.x JSON 对象。

硬性要求:
1. 只输出 JSON 本体,不要任何解释、Markdown 标记或代码围栏以外的文字。
2. 结构必须是:{{"openapi":"3.0.0","info":{{"title":...,"version":...}},"paths":{{...}}}},paths 不能为空。
3. paths 的键是接口路径(如 /api/v1/users),值按 HTTP 方法小写键(get/post/put/delete/patch)组织。
4. 每个 operation 尽量给出:summary(接口名称)、description、tags(按文档章节/模块分组,取第一个为主标签)、parameters(query/path/header 参数,含 name/in/required/schema.description)、requestBody(content.application/json.schema,从请求参数表/示例还原 properties 与类型)、responses(至少 "200",从响应字段表/示例还原 schema)。
5. 只收录文档里真实存在的接口,禁止臆造接口、参数或字段;文档没写明的字段类型用 string 兜底,required 只在文档明确标注必填时置 true。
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
    model = get_text_model()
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
    """逐接口评估还原完整度,给前端预览/质量报告用。warnings 全空即结构完整。"""
    rows: list[dict[str, Any]] = []
    for path, item in _as_dict(spec.get("paths")).items():
        if not isinstance(item, dict):
            continue
        for method, op in item.items():
            if not isinstance(method, str) or method.lower() not in _HTTP_METHODS or not isinstance(op, dict):
                continue
            raw_params = op.get("parameters")
            params = raw_params if isinstance(raw_params, list) else []
            body_props = _body_properties(op)
            warnings: list[str] = []
            if method.lower() in _METHODS_WITH_BODY and not op.get("requestBody"):
                warnings.append("缺请求体定义")
            if not params and not body_props:
                warnings.append("无参数信息")
            body_types = {
                (p or {}).get("type", "string")
                for p in body_props.values()
                if isinstance(p, dict)
            }
            if body_props and body_types <= {"string"}:
                warnings.append("字段类型全为 string(文档未标注类型?)")
            if not _has_success_schema(op):
                warnings.append("响应无结构定义")
            summary = op.get("summary")
            rows.append({
                "method": method.upper(),
                "path": path,
                "summary": summary if isinstance(summary, str) else "",
                "tag": _first_tag(op),
                "parameter_count": len(params) + len(body_props),
                "warnings": warnings,
            })
    rows.sort(key=lambda r: (r["tag"], r["path"], r["method"]))
    need_review = sum(1 for r in rows if r["warnings"])
    return {
        "rows": rows,
        "summary": {"total": len(rows), "need_review": need_review},
    }


async def convert_doc_text_to_openapi(doc_text: str, filename: str) -> dict[str, Any]:
    """把抽取出的文档文本转换为 OpenAPI spec dict;失败抛 ValueError。"""
    if not doc_text.strip():
        raise ValueError("文档文本为空,无法转换")

    model = _get_model()
    messages: list[dict[str, str]] = [
        {"role": "user", "content": _CONVERT_PROMPT.format(doc_text=doc_text)},
    ]
    last_error = "未知错误"
    for attempt in range(2):
        response = await model.ainvoke(messages)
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
                "API 文档转换成功: %s,接口数=%d(第 %d 次尝试)",
                filename, len(spec["paths"]), attempt + 1,
            )
            return spec
        except (json.JSONDecodeError, ValueError) as e:
            last_error = str(e)[:500]
            logger.warning("API 文档转换校验失败(第 %d 次): %s", attempt + 1, last_error)
            messages = [
                {"role": "user", "content": _CONVERT_PROMPT.format(doc_text=doc_text)},
                {"role": "assistant", "content": content[:2000]},
                {"role": "user", "content": _RETRY_PROMPT.format(error=last_error)},
            ]
    raise ValueError(f"LLM 两轮转换均未产出合法 OpenAPI 文档: {last_error}")
