"""API 自动化测试 Capability（方案 A：远程委托）。

委托给 ai-automatic-test-platform 的 ``api_agent``：OpenAPI 文档解析与端点
管理、测试计划/代码生成、执行与修复、报告。流程基类见
``deeptutor.testlab.remote_capability``。
"""

from __future__ import annotations

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.capabilities.api_test.config import ApiTestRequestConfig
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability


class ApiTestCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("api_test")

    ASSISTANT_ID = "api_agent"
    CONFIG_MODEL = ApiTestRequestConfig
    RUN_STAGE = "executing"

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述 API 测试任务，例如：解析用户服务 OpenAPI 文档并为 /users 生成测试计划。"
            if zh
            else "Describe the API testing task, e.g.: parse the OpenAPI doc and generate a plan for /users."
        )


__all__ = ["ApiTestCapability", "ApiTestRequestConfig"]
