"""Testlab 扩展的运行时设置。

配置优先级（高 → 低）：
1. 单次请求的 ``config_overrides``（由 Capability 自行合并，本模块不感知）
2. 环境变量 ``TESTLAB_*``
3. JSON 配置文件 ``<runtime_data_root>/user/settings/testlab.json``
4. 本文件中的默认值

注意：与项目根目录的 ``.env``（被 DeepTutor 刻意忽略）不同，这里的配置文件
遵循 DeepTutor 的 data/user/settings 约定。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 默认值对齐 ai-automatic-test-platform：
# - LangGraph Server（start_server_postgres.py）默认监听 :2026
# - 演示项目/文件夹/用户 ID 与 backend/app/main.py 中的 DEFAULT_* 一致
_DEFAULTS = {
    "langgraph_base_url": "http://127.0.0.1:2026",
    "rest_base_url": "http://127.0.0.1:8002",
    "project_identifier": "PR-0001",
    "folder_id": "00000000-0000-0000-0000-000000000101",
    "user_id": "00000000-0000-0000-0000-000000000001",
    "template_type": "test_case",
    "enable_rag": True,
    "connect_timeout_s": 10.0,
    "request_timeout_s": 600.0,
}

_ENV_MAP = {
    "langgraph_base_url": "TESTLAB_LANGGRAPH_BASE_URL",
    "rest_base_url": "TESTLAB_REST_BASE_URL",
    "project_identifier": "TESTLAB_PROJECT_IDENTIFIER",
    "folder_id": "TESTLAB_FOLDER_ID",
    "user_id": "TESTLAB_USER_ID",
    "template_type": "TESTLAB_TEMPLATE_TYPE",
    "enable_rag": "TESTLAB_ENABLE_RAG",
    "connect_timeout_s": "TESTLAB_CONNECT_TIMEOUT_S",
    "request_timeout_s": "TESTLAB_REQUEST_TIMEOUT_S",
}


def _settings_file() -> Path | None:
    try:
        from deeptutor.runtime.home import get_runtime_data_root

        return get_runtime_data_root() / "user" / "settings" / "testlab.json"
    except Exception:  # noqa: BLE001 — 运行时根未能定位时退化为纯环境变量
        return None


@dataclass(frozen=True, slots=True)
class TestlabSettings:
    """testlab 扩展的全局配置快照。"""

    langgraph_base_url: str = _DEFAULTS["langgraph_base_url"]
    rest_base_url: str = _DEFAULTS["rest_base_url"]
    project_identifier: str = _DEFAULTS["project_identifier"]
    folder_id: str = _DEFAULTS["folder_id"]
    user_id: str = _DEFAULTS["user_id"]
    template_type: str = _DEFAULTS["template_type"]
    enable_rag: bool = _DEFAULTS["enable_rag"]
    connect_timeout_s: float = _DEFAULTS["connect_timeout_s"]
    request_timeout_s: float = _DEFAULTS["request_timeout_s"]

    @classmethod
    def load(cls) -> "TestlabSettings":
        overrides: dict[str, Any] = {}

        path = _settings_file()
        if path is not None and path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    overrides.update(raw)
            except (OSError, ValueError) as exc:
                logger.warning("testlab: 无法读取 %s，使用环境变量/默认值: %s", path, exc)

        for key, env_name in _ENV_MAP.items():
            if env_name in os.environ:
                overrides[key] = os.environ[env_name]

        if "enable_rag" in overrides:
            overrides["enable_rag"] = _coerce_bool(overrides["enable_rag"])
        for key in ("connect_timeout_s", "request_timeout_s"):
            if key in overrides:
                overrides[key] = float(overrides[key])

        known = {f.name for f in fields(cls)}
        unknown = set(overrides) - known
        if unknown:
            logger.warning("testlab: 忽略的未知配置键: %s", sorted(unknown))
        return cls(**{k: v for k, v in overrides.items() if k in known})

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


__all__ = ["TestlabSettings"]
