"""perf_test 的每请求配置模型（与 PerfAgentContext 对齐，无专有字段）。"""

from __future__ import annotations

from typing import Any

from deeptutor.testlab.base_config import RemoteAgentRequestConfig


class PerfTestRequestConfig(RemoteAgentRequestConfig):
    """性能测试暂无单域专有字段，直接使用共享基类。"""


def validate_perf_test_config(
    raw_config: dict[str, Any] | None,
) -> PerfTestRequestConfig:
    return PerfTestRequestConfig.model_validate(raw_config or {})


__all__ = ["PerfTestRequestConfig", "validate_perf_test_config"]
