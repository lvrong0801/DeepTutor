# -*- coding: utf-8 -*-
"""YAML 测试数据 + 平台数据集加载

两类数据源:
1. 本地 data/*.yaml:`load_yaml` / `load_case`
2. 平台「数据集」页维护的数据(api/web/perf 三模块):`load_platform_dataset` ——
   经平台 REST 读取(内部令牌),脚本报错提示写清配什么环境变量。

平台执行链路(run_tests / execute_api_script / 用例执行)会自动注入
APITEST_PLATFORM_URL / APITEST_PLATFORM_TOKEN / APITEST_PROJECT_IDENTIFIER;
本地手动执行时在 config/settings.py 或环境变量里补齐这三个即可。
"""
import json
import os
import urllib.request
from pathlib import Path

import yaml

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# ---- 平台连接(执行链路注入为主,环境变量/默认值兜底) ----
PLATFORM_URL = os.getenv("APITEST_PLATFORM_URL", "http://localhost:8002").rstrip("/")
PLATFORM_TOKEN = os.getenv("APITEST_PLATFORM_TOKEN", "")
DEFAULT_MODULE = os.getenv("APITEST_DATASET_MODULE", "api")

_dataset_cache: dict[tuple[str, str, str], object] = {}


def load_yaml(filename: str) -> dict:
    """加载 data 目录下的 YAML 文件，返回 dict。

    例：load_yaml("demo_data.yaml")
    """
    path = DATA_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"数据文件不存在: {path}")
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data or {}


def load_case(filename: str, key: str) -> list:
    """加载 YAML 中某个用例列表（list[dict]），便于 pytest 参数化。

    例：load_case("demo_data.yaml", "demo") -> [ {...}, {...} ]
    """
    data = load_yaml(filename)
    cases = data.get(key, [])
    if not isinstance(cases, list):
        raise TypeError(f"用例键 '{key}' 应为列表(list[dict])，实际为 {type(cases).__name__}")
    return cases


def _platform_get(path: str) -> dict:
    if not PLATFORM_TOKEN:
        raise RuntimeError(
            "读取平台数据集需要 APITEST_PLATFORM_TOKEN(平台执行链路自动注入;"
            "本地手动执行请在环境变量或 config/settings.py 中补齐)"
        )
    url = f"{PLATFORM_URL}{path}"
    req = urllib.request.Request(
        url,
        headers={"X-Internal-Token": PLATFORM_TOKEN, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"访问平台接口失败 {url}: {e}") from e


def _list_dataset_items(project: str, module: str) -> list:
    from urllib.parse import urlencode

    payload = _platform_get(
        f"/api/v2/projects/{project}/datasets?" + urlencode({"module": module})
    )
    return payload.get("items") or (payload.get("data") or {}).get("items") or payload.get("data") or []


def load_platform_dataset(name: str, project: str | None = None, module: str | None = None):
    """按名称读取平台「数据集」内容(带进程内缓存)。

    kind=json 返回解析后的对象(dict);kind=table 返回行数组(list[dict],键为表头);
    kind=text 返回原文(str)。不存在或读取失败时抛出带排查指引的异常。

    例:
        env_data = load_platform_dataset("测试环境url及账号")
        username, password = env_data["username"], env_data["password"]
    """
    project = (project or os.getenv("APITEST_PROJECT_IDENTIFIER") or "PR-1").strip()
    module = (module or DEFAULT_MODULE).strip()
    cache_key = (project, module, name)
    if cache_key in _dataset_cache:
        return _dataset_cache[cache_key]

    dataset_id = next(
        (str(it.get("id")) for it in _list_dataset_items(project, module) if it.get("name") == name),
        None,
    )
    if dataset_id is None:
        raise KeyError(
            f"平台数据集不存在: project={project} module={module} name={name}"
            "(到「数据集」页确认名称与模块归属)"
        )
    detail = _platform_get(f"/api/v2/projects/{project}/datasets/{dataset_id}")
    content = detail.get("content")
    if content is None:
        content = (detail.get("data") or {}).get("content")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            pass  # text 类数据集保持原文
    _dataset_cache[cache_key] = content
    return content


def pick_env_dataset_url(project: str | None = None, module: str | None = None):
    """自动发现「环境数据集」:项目里唯一一个含 url 字段的 kind=json 数据集。

    Returns:
        (name, url) 元组;找不到或存在多个(歧义)时返回 (None, None)。
    """
    project = (project or os.getenv("APITEST_PROJECT_IDENTIFIER") or "PR-1").strip()
    module = (module or DEFAULT_MODULE).strip()
    cache_key = (project, module, "__env_url__")
    if cache_key in _dataset_cache:
        return _dataset_cache[cache_key]
    candidates: list[tuple[str, str]] = []
    try:
        for it in _list_dataset_items(project, module):
            if it.get("kind") != "json":
                continue
            name = str(it.get("name") or "")
            try:
                content = load_platform_dataset(name, project, module)
            except Exception:
                continue
            url = content.get("url") if isinstance(content, dict) else None
            if url:
                candidates.append((name, str(url).rstrip("/")))
                if len(candidates) > 1:
                    break  # 歧义立省
    except Exception as e:
        print(f"[data_loader] 自动发现环境数据集失败,忽略: {e}")
        candidates = []
    result = candidates[0] if len(candidates) == 1 else (None, None)
    _dataset_cache[cache_key] = result
    return result


def resolve_base_url(default: str) -> str:
    """接口 base_url 解析顺序(均去掉尾部斜杠):

    1. 环境变量 APITEST_BASE_URL(平台注入,最高优先)
    2. 环境变量 APITEST_ENV_DATASET 指定名称的平台数据集的 `url` 字段
    3. 自动发现:项目里唯一带 url 字段的数据集(零配置)
    4. config/settings.py 对应环境的 api_base_url(default 入参)
    """
    env_url = os.getenv("APITEST_BASE_URL")
    if env_url:
        return env_url.rstrip("/")
    ds_name = os.getenv("APITEST_ENV_DATASET", "").strip()
    if ds_name:
        try:
            url = load_platform_dataset(ds_name).get("url")
        except Exception as e:
            print(f"[data_loader] 从数据集 {ds_name} 读 url 失败,回退自动发现: {e}")
            url = None
        if url:
            return str(url).rstrip("/")
    _, discovered_url = pick_env_dataset_url()
    if discovered_url:
        return discovered_url
    return default.rstrip("/")
