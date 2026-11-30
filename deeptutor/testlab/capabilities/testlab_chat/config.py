"""testlab_chat 的每请求配置模型（与 ChatAgentContext 对齐，通用形态）。"""

from __future__ import annotations

from typing import Any

from deeptutor.testlab.base_config import RemoteAgentRequestConfig


class TestlabChatRequestConfig(RemoteAgentRequestConfig):
    """测试顾问对话无单域专有字段，直接使用共享基类。"""


def validate_testlab_chat_config(
    raw_config: dict[str, Any] | None,
) -> TestlabChatRequestConfig:
    return TestlabChatRequestConfig.model_validate(raw_config or {})


__all__ = ["TestlabChatRequestConfig", "validate_testlab_chat_config"]
