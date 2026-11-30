"""Web UI 自动化测试 Capability（方案 A：远程委托）。

委托给 ai-automatic-test-platform 的 ``web_agent``：浏览器 UI 测试的
设计、录制与执行（远程侧经 MCP 驱动浏览器）。流程基类见
``deeptutor.testlab.remote_capability``。
"""

from __future__ import annotations

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.capabilities.web_test.config import WebTestRequestConfig
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability


class WebTestCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("web_test")

    ASSISTANT_ID = "web_agent"
    CONFIG_MODEL = WebTestRequestConfig
    RUN_STAGE = "executing"
    # WebAgentContext 不接收 enable_rag 字段
    SUPPORTS_RAG = False

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述 Web UI 测试任务，例如：为订单列表页录制端到端冒烟脚本。"
            if zh
            else "Describe the web UI testing task, e.g.: record an E2E smoke script for the order list page."
        )


__all__ = ["WebTestCapability", "WebTestRequestConfig"]
