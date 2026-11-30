"""基础设施工具库 Capability（方案 A：远程委托）。

委托给 ai-automatic-test-platform 的 ``infra_agent``：用自然语言登记与
维护「工具库」里的数据库与 SSH 服务器目标，并做通达性测试。

注意：InfraAgentContext 不接收 enable_rag，SUPPORTS_RAG=False。
"""

from __future__ import annotations

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.capabilities.infra_ops.config import InfraOpsRequestConfig
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability


class InfraOpsCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("infra_ops")

    ASSISTANT_ID = "infra_agent"
    CONFIG_MODEL = InfraOpsRequestConfig
    RUN_STAGE = "executing"
    SUPPORTS_RAG = False

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述目标登记需求，例如：登记一台 MySQL 目标（10.1.2.3:3306）并测连通。"
            if zh
            else "Describe the infra target, e.g.: register a MySQL target (10.1.2.3:3306) and test connectivity."
        )


__all__ = ["InfraOpsCapability", "InfraOpsRequestConfig"]
