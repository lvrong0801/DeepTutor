"""api_test 的每请求配置模型（与 APIAgentContext 对齐，无专有字段）。"""

from __future__ import annotations

from typing import Any

from deeptutor.testlab.base_config import RemoteAgentRequestConfig


class ApiTestRequestConfig(RemoteAgentRequestConfig):
    """API 测试暂无单域专有字段，直接使用共享基类。"""


def validate_api_test_config(
    raw_config: dict[str, Any] | None,
) -> ApiTestRequestConfig:
    return ApiTestRequestConfig.model_validate(raw_config or {})


__all__ = ["ApiTestRequestConfig", "validate_api_test_config"]
