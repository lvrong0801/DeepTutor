"""测试用例生成 Capability（方案 A：远程委托）。

把用户诉求转发给 ai-automatic-test-platform 的 ``testcase_generator_agent``
LangGraph 图，并将其 SSE 事件流翻译成 DeepTutor StreamEvent。
流程基类见 ``deeptutor.testlab.remote_capability``。
"""

from __future__ import annotations

from typing import Any

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.base_config import RemoteAgentRequestConfig
from deeptutor.testlab.capabilities.testcase_generate.config import (
    TestcaseGenerateRequestConfig,
)
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability
from deeptutor.testlab.settings import TestlabSettings


class TestcaseGenerateCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("testcase_generate")

    ASSISTANT_ID = "testcase_generator_agent"
    CONFIG_MODEL = TestcaseGenerateRequestConfig
    RUN_STAGE = "generating"

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述要测试的需求，例如：为 /login 接口生成登录功能测试用例。"
            if zh
            else "Please describe what to test, e.g.: generate login test cases for /login."
        )

    def no_response_message(self, zh: bool) -> str:
        return (
            "远程生成已完成，但未返回可落盘的文本；请在测试平台查看生成的用例。"
            if zh
            else "Remote generation finished with no text reply; check the test platform UI."
        )

    def build_remote_context(
        self, cfg: RemoteAgentRequestConfig, settings: TestlabSettings
    ) -> dict[str, Any]:
        remote = super().build_remote_context(cfg, settings)
        # TestCaseGeneratorContext 专有字段：用例模板类型
        if isinstance(cfg, TestcaseGenerateRequestConfig):
            remote["template_type"] = cfg.template_type
        return remote


__all__ = ["TestcaseGenerateCapability", "TestcaseGenerateRequestConfig"]
