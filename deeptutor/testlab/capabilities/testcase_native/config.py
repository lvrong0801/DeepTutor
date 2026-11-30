"""testcase_native 的每请求配置模型。"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from deeptutor.testlab.base_config import RemoteAgentRequestConfig


class TestcaseNativeRequestConfig(RemoteAgentRequestConfig):
    max_tool_steps: int = Field(
        default=16,
        ge=1,
        le=40,
        description="进程内 agent loop 的最大工具调用轮数（护栏）",
    )
    default_priority: str = Field(
        default="medium",
        pattern="^(low|medium|high|critical)$",
        description="模型未显式指定优先级时的兜底值",
    )


def validate_testcase_native_config(
    raw_config: dict[str, Any] | None,
) -> TestcaseNativeRequestConfig:
    return TestcaseNativeRequestConfig.model_validate(raw_config or {})


__all__ = ["TestcaseNativeRequestConfig", "validate_testcase_native_config"]
