"""security_test 的每请求配置模型（与 SecurityAgentContext 对齐 + 授权字段）。"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from deeptutor.testlab.base_config import RemoteAgentRequestConfig


class SecurityTestRequestConfig(RemoteAgentRequestConfig):
    target: str = Field(
        default="",
        description="渗透测试目标（域名/IP/URL）。必填；缺失时 capability 拒绝执行。",
    )
    authorization_confirmed: bool = Field(
        default=False,
        description="是否已经得到对该目标进行渗透测试的书面/明示授权。未为 true 时拒绝执行。",
    )


def validate_security_test_config(
    raw_config: dict[str, Any] | None,
) -> SecurityTestRequestConfig:
    return SecurityTestRequestConfig.model_validate(raw_config or {})


__all__ = ["SecurityTestRequestConfig", "validate_security_test_config"]
