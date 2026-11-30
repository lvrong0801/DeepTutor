"""批量调接口造数工具(API 测试 agent)

典型场景:用户说「调用创建用户接口创建 100 个用户,把用户名密码保存成数据集」。
batch_call_api 按 body_template 循环物化占位符并发起 HTTP 写调用,
把每次实际发送的入参(含生成的随机值)收集为表格行,可直接落盘为本模块数据集
(页面可见,支持导出 excel/csv)。
"""

import asyncio
import json
import random
import re
import secrets
import string
import time
import uuid as uuid_mod
from typing import Any, Optional

import httpx
from langchain_core.tools import tool
from sqlalchemy import select

from deeptutor.testlab_backend.agents.base.dataset_tools import DatasetSaveError, save_dataset_rows
from deeptutor.testlab_backend.config.database import get_db
from deeptutor.testlab_backend.models.project import Project

MAX_BATCH_CALLS = 1000
MAX_CONSECUTIVE_FAILURES = 10
_ALLOWED_METHODS = {"POST", "PUT", "PATCH"}

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z_]+)(?::([^}]*))?\s*\}\}")


def _rand_str(n: int) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


def _rand_password() -> str:
    # 12 位:大小写+数字各保底 2 个,其余随机
    picks = (
        [secrets.choice(string.ascii_uppercase) for _ in range(2)]
        + [secrets.choice(string.ascii_lowercase) for _ in range(2)]
        + [secrets.choice(string.digits) for _ in range(2)]
        + [
            secrets.choice(string.ascii_letters + string.digits)
            for _ in range(6)
        ]
    )
    random.SystemRandom().shuffle(picks)
    return "".join(picks)


def _iteration_context(i: int, count: int) -> dict[str, str]:
    """每次迭代的占位符值;同一占位符在一次迭代内保持一致(如 password 与确认密码)。"""
    seq = str(i).zfill(len(str(count)))
    return {
        "i": str(i),
        "seq": seq,
        "username": f"user_{seq}",
        "password": _rand_password(),
        "email": f"user_{seq}@example.com",
        "phone": "13" + "".join(secrets.choice(string.digits) for _ in range(9)),
        "uuid": str(uuid_mod.uuid4()),
        "timestamp": str(int(time.time())),
        "date": time.strftime("%Y-%m-%d"),
    }


def _materialize(template: str, ctx: dict[str, str]) -> str:
    def _sub(match: re.Match) -> str:
        name, arg = match.group(1).lower(), match.group(2)
        if name == "rand_str":
            n = int(arg) if arg and arg.isdigit() else 8
            return _rand_str(min(n, 64))
        if name == "rand_int":
            bounds = (arg or "1:1000000").split(":", 1)
            try:
                lo, hi = int(bounds[0]), int(bounds[1])
            except (ValueError, IndexError):
                lo, hi = 1, 1_000_000
            return str(random.randint(lo, max(lo, hi)))
        if name in ctx:
            return ctx[name]
        return match.group(0)  # 未知占位符原样保留(可能是服务端自己的模板语法)

    return _PLACEHOLDER_RE.sub(_sub, template)


def _extract_path(payload: Any, path: str) -> Any:
    node = payload
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node


@tool
async def batch_call_api(
    project_identifier: str,
    method: str,
    url: str,
    count: int,
    body_template: str,
    headers_json: str = "",
    dataset_name: Optional[str] = None,
    dataset_description: Optional[str] = None,
    overwrite: bool = False,
    extract: str = "",
    concurrency: int = 1,
    timeout_seconds: float = 15.0,
) -> str:
    """按模板循环调用某个写接口 N 次(造数/冒烟),收集每次实际入参,可选保存为数据集。

    Args:
        project_identifier: 项目标识,由运行时上下文注入,不要询问用户
        method: HTTP 方法,仅支持 POST/PUT/PATCH
        url: 完整 http(s) 地址(不要在无确据时压本平台鉴权接口)
        count: 调用次数(1~1000)
        body_template: JSON 请求体模板,支持占位符(每次迭代重新物化):
            {{i}} 序号(1 起)、{{seq}} 等宽序号(如 007)、{{username}} user_NNN、
            {{password}} 随机 12 位密码、{{email}}、{{phone}}、{{uuid}}、
            {{timestamp}}、{{date}}、{{rand_int:a:b}}、{{rand_str:n}};
            同名占位符在一次迭代内取值一致
        headers_json: 请求头 JSON(可选,如 '{"Authorization":"Bearer xxx"}')
        dataset_name: 传了就把每次实际入参+结果列保存为本模块表格数据集(页面可导出 excel/csv)
        dataset_description: 数据集备注(可选)
        overwrite: 同名数据集存在时是否覆盖(覆盖前先征得用户确认)
        extract: 逗号分隔的响应字段点路径(如 "data.id,data.token"),作为 resp_* 列并入结果
        concurrency: 并发数 1~20(默认 1 串行,造数建议保守)
        timeout_seconds: 单请求超时秒数

    返回 JSON:成功/失败统计、中止原因、样例行、数据集落盘结果;
    连续失败 10 次会提前中止(防配置错误打爆被测服务),已收集的行仍会保存。
    """
    method = method.strip().upper()
    if method not in _ALLOWED_METHODS:
        return json.dumps(
            {"success": False, "error": f"仅支持 {'/'.join(sorted(_ALLOWED_METHODS))} 写方法,收到 {method}"},
            ensure_ascii=False,
        )
    if not (url.startswith("http://") or url.startswith("https://")):
        return json.dumps(
            {"success": False, "error": "url 必须是完整 http(s) 地址"},
            ensure_ascii=False,
        )
    if not (1 <= count <= MAX_BATCH_CALLS):
        return json.dumps(
            {"success": False, "error": f"count 需在 1~{MAX_BATCH_CALLS} 之间,收到 {count}"},
            ensure_ascii=False,
        )
    concurrency = max(1, min(int(concurrency), 20))
    headers: dict[str, str] = {}
    if headers_json.strip():
        try:
            parsed = json.loads(headers_json)
            if not isinstance(parsed, dict):
                raise ValueError("headers_json 必须是 JSON 对象")
            headers = {str(k): str(v) for k, v in parsed.items()}
        except (json.JSONDecodeError, ValueError) as e:
            return json.dumps({"success": False, "error": f"headers_json 解析失败: {e}"}, ensure_ascii=False)
    extract_paths = [p.strip() for p in extract.split(",") if p.strip()]

    rows: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    ok_count = 0
    fail_count = 0
    consecutive_failures = 0
    aborted: Optional[str] = None
    started = time.time()

    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        semaphore = asyncio.Semaphore(concurrency)
        abort_event = asyncio.Event()

        async def _one(i: int) -> None:
            nonlocal ok_count, fail_count, consecutive_failures, aborted
            if abort_event.is_set():
                return
            async with semaphore:
                if abort_event.is_set():
                    return
                ctx = _iteration_context(i, count)
                body_text = _materialize(body_template, ctx)
                row: dict[str, Any] = {"_seq": i}
                try:
                    body_obj = json.loads(body_text)
                    if isinstance(body_obj, dict):
                        row.update(body_obj)
                    else:
                        row["_body"] = body_text
                except json.JSONDecodeError:
                    row["_body"] = body_text

                call_headers = dict(headers)
                if "content-type" not in {k.lower() for k in call_headers}:
                    call_headers["Content-Type"] = "application/json"
                t0 = time.time()
                try:
                    resp = await client.request(
                        method, url, content=body_text.encode("utf-8"), headers=call_headers
                    )
                    elapsed_ms = int((time.time() - t0) * 1000)
                    row["_status"] = resp.status_code
                    row["_elapsed_ms"] = elapsed_ms
                    success = resp.status_code < 400
                    row["_ok"] = success
                    if extract_paths:
                        try:
                            payload = resp.json()
                        except ValueError:
                            payload = None
                        for path in extract_paths:
                            row[f"resp_{path.replace('.', '_')}"] = _extract_path(payload, path)
                    if success:
                        ok_count += 1
                        consecutive_failures = 0
                    else:
                        fail_count += 1
                        consecutive_failures += 1
                        if len(failures) < 5:
                            failures.append(
                                {"seq": i, "status": resp.status_code, "body": resp.text[:200]}
                            )
                except Exception as e:  # 网络/超时等 transport 错误
                    row["_status"] = None
                    row["_elapsed_ms"] = int((time.time() - t0) * 1000)
                    row["_ok"] = False
                    fail_count += 1
                    consecutive_failures += 1
                    if len(failures) < 5:
                        failures.append({"seq": i, "error": f"{type(e).__name__}: {e}"})
                rows.append(row)
                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES and not abort_event.is_set():
                    aborted = f"连续失败 {MAX_CONSECUTIVE_FAILURES} 次,已提前中止(检查 URL/鉴权/服务可用性)"
                    abort_event.set()

        await asyncio.gather(*(_one(i) for i in range(1, count + 1)))

    if abort_event.is_set() and ok_count + fail_count < count:
        # 串行时被中止循环已停止;并发时剩余任务自然跳过,补齐语义
        aborted = aborted or f"连续失败 {MAX_CONSECUTIVE_FAILURES} 次,已提前中止"

    dataset_info: Optional[dict[str, Any]] = None
    save_error: Optional[str] = None
    if dataset_name:
        async for db in get_db():
            project = (
                await db.execute(
                    select(Project).where(Project.identifier == project_identifier)
                )
            ).scalar_one_or_none()
            if project is None:
                save_error = f"项目 {project_identifier} 不存在,数据集未保存"
                break
            rows.sort(key=lambda r: r.get("_seq", 0))
            try:
                dataset = await save_dataset_rows(
                    db,
                    project_id=project.id,
                    module="api",
                    name=dataset_name,
                    rows=rows,
                    description=dataset_description
                    or f"batch_call_api 造数:{method} {url} × {count}",
                    overwrite=overwrite,
                )
                dataset_info = {
                    "id": str(dataset.id),
                    "name": dataset.name,
                    "row_count": dataset.row_count,
                }
            except DatasetSaveError as e:
                save_error = str(e)
            break

    rows.sort(key=lambda r: r.get("_seq", 0))
    duration_ms = int((time.time() - started) * 1000)
    attempted = ok_count + fail_count
    return json.dumps(
        {
            "success": save_error is None,
            "method": method,
            "url": url,
            "requested": count,
            "attempted": attempted,
            "ok": ok_count,
            "failed": fail_count,
            "aborted": aborted,
            "duration_ms": duration_ms,
            "dataset": dataset_info,
            "save_error": save_error,
            "sample_rows": rows[:3],
            "failures": failures,
            "message": (
                f"已调用 {attempted}/{count} 次:成功 {ok_count}、失败 {fail_count}"
                + (f";{aborted}" if aborted else "")
                + (
                    f";入参已保存到数据集「{dataset_info['name']}」({dataset_info['row_count']} 行,"
                    "页面可导出 excel/csv)"
                    if dataset_info
                    else ""
                )
                + (f";数据集保存失败: {save_error}" if save_error else "")
            ),
        },
        ensure_ascii=False,
    )


batch_call_api.name = "batch_call_api"
batch_call_api.description = (
    "按模板循环调用写接口 N 次(造数/冒烟,仅 POST/PUT/PATCH),占位符逐次物化"
    "({{i}}/{{seq}}/{{username}}/{{password}}/{{email}}/{{phone}}/{{uuid}}/"
    "{{rand_int:a:b}}/{{rand_str:n}} 等),收集每次实际入参与结果列;"
    "传 dataset_name 直接保存为 API 测试模块表格数据集(页面可导出 excel/csv)。"
    "连续失败 10 次提前中止。执行前向用户复述 URL/方法/次数/body 模板并获确认。"
)
