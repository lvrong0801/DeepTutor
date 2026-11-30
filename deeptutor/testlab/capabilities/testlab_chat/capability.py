"""测试领域顾问对话 Capability（方案 A：远程委托）。

委托给 ai-automatic-test-platform 的 ``chat_agent``：资深测试工程师顾问，
覆盖功能/自动化/接口/性能/安全/移动端测试理论答疑与需求分析协作。

与 DeepTutor 自带的 ``chat`` 不同：此 capability 的路由、提示词、记忆
都在测试域语境内，供测试工作台场景调用。
"""

from __future__ import annotations

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.capabilities.testlab_chat.config import TestlabChatRequestConfig
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability


class TestlabChatCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("testlab_chat")

    ASSISTANT_ID = "chat_agent"
    CONFIG_MODEL = TestlabChatRequestConfig
    RUN_STAGE = "responding"

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请直接提出测试相关问题，例如：等价类和边界值怎么配合设计用例？"
            if zh
            else "Ask a testing question, e.g.: how should equivalence partitioning pair with boundary value analysis?"
        )


__all__ = ["TestlabChatCapability", "TestlabChatRequestConfig"]
